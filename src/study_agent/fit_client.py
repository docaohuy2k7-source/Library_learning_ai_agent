"""HTTP client for the faculty FIT API (OpenAI-compatible /chat/completions)."""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

DEFAULT_BASE_URL = "https://api-fit.hcmus.edu.vn/v1"
DEFAULT_MODEL = "Qwen-27B"


def _flag(name: str, default: str = "1") -> bool:
    return os.getenv(name, default).strip().lower() not in ("0", "false", "no", "off")


# Các cài đặt đọc LÚC TẠO client (sau khi web.py nạp .env), không đọc lúc import.
# FIT_NO_THINK: tắt "thinking" của Qwen3 (suy luận ẩn trước câu trả lời).


class ApiError(RuntimeError):
    """HTTP/API failure. `fatal` = retrying the same request cannot help (401/403/404...).
    `code` = HTTP status (0 = network error); `overloaded` = server busy/timed out (502/503/504/429)."""
    def __init__(self, msg: str, fatal: bool = False, code: int = 0):
        super().__init__(msg)
        self.fatal, self.code = fatal, code

    @property
    def overloaded(self) -> bool:
        return self.code in (429, 502, 503, 504)


def _http_message(code: int, method: str, path: str, body: str) -> str:
    """Readable error: nginx HTML pages are replaced by a short Vietnamese explanation."""
    if code in (502, 503, 504) and "<html" in body.lower():
        what = "quá thời gian chờ" if code == 504 else "quá tải hoặc đang khởi động lại"
        return (f"HTTP {code} on {method} {path}: máy chủ AI {what}. "
                "Thử sinh lại sau ít phút; nếu lặp lại thường xuyên, báo quản trị máy chủ AI.")
    return f"HTTP {code} on {method} {path}: {body}"


class FitClient:
    """OpenAI-compatible client.

    Streaming (default): the server sends tokens as they are generated, so a gateway idle-timeout (nginx 504)
    is not hit by long generations. If the server refuses streaming, the client falls back to a normal request
    for the rest of the session. Disable with FIT_STREAM=0."""

    def __init__(self, base_url: str, model: str, api_key: str, timeout: int = 180, stream: bool | None = None,
                 no_think: bool | None = None):
        self.base = base_url.rstrip("/")
        self.model, self.api_key, self.timeout = model, api_key.strip(), timeout
        self.stream = _flag("FIT_STREAM") if stream is None else stream
        self.no_think = _flag("FIT_NO_THINK") if no_think is None else no_think
        self.template_kwargs = self.no_think          # tắt nếu máy chủ không nhận trường chat_template_kwargs

    RETRY_CODES = (429, 502, 503)          # busy: short waits, a few tries
    TIMEOUT_CODES = (504,)                 # gateway timeout: the same long request will likely time out again
    RETRY_WAIT_S = 3
    TIMEOUT_WAIT_S = 15

    def _open(self, method: str, path: str, data: bytes | None, accept: str = "application/json"):
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={
            "Content-Type": "application/json",
            "Accept": accept,
            "User-Agent": "Mozilla/5.0 (library-learning-agent)",
            "Authorization": f"Bearer {self.api_key}",
        })
        return urllib.request.urlopen(req, timeout=self.timeout)

    def _request(self, method: str, path: str, payload: dict | None = None,
                 attempts: int = 3, reader=None) -> dict | str:
        """`reader(resp)` parses the response (default: JSON). 504 is retried once, after a longer wait."""
        data = json.dumps(payload).encode() if payload is not None else None
        accept = "text/event-stream" if reader else "application/json"
        timeouts = 0
        for attempt in range(1, attempts + 1):
            try:
                with self._open(method, path, data, accept) as resp:
                    return reader(resp) if reader else json.load(resp)
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "replace")[:500]
                err = ApiError(_http_message(e.code, method, path, body),
                               fatal=e.code in (400, 401, 403, 404, 422), code=e.code)
                if e.code in self.TIMEOUT_CODES and timeouts == 0 and attempt < attempts:
                    timeouts += 1
                    time.sleep(self.TIMEOUT_WAIT_S)
                    continue
                if e.code in self.RETRY_CODES and attempt < attempts:
                    time.sleep(self.RETRY_WAIT_S * attempt)            # server busy/down: wait, then retry
                    continue
                raise err from e
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if attempt < attempts:
                    time.sleep(self.RETRY_WAIT_S * attempt)
                    continue
                raise ApiError(f"Network error on {method} {path}: {e}") from e
            except json.JSONDecodeError as e:
                raise ApiError(f"Non-JSON response on {method} {path}", fatal=True) from e
        raise ApiError(f"No response on {method} {path}")             # unreachable (attempts >= 1)

    @staticmethod
    def _read_stream(resp) -> str:
        """Join `choices[0].delta.content` from server-sent events. A server that ignored `stream`
        and sent one JSON body is accepted too."""
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "event-stream" not in ctype:
            data = json.load(resp)
            return data["choices"][0]["message"]["content"]
        parts, finished = [], False
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            chunk = line[5:].strip()
            if chunk == "[DONE]":
                finished = True
                break
            try:
                ev = json.loads(chunk)
            except json.JSONDecodeError:
                continue
            if ev.get("error"):
                raise ApiError(f"Stream error: {str(ev['error'])[:300]}")
            for ch in ev.get("choices") or []:
                piece = (ch.get("delta") or {}).get("content") or (ch.get("message") or {}).get("content")
                if piece:
                    parts.append(piece)
                if ch.get("finish_reason"):
                    finished = True
        if not parts:
            raise ApiError("Stream ended without content" + ("" if finished else " (connection closed early)"))
        return "".join(parts)

    def list_models(self) -> list[str]:
        data = self._request("GET", "/models")
        return [m.get("id", "") for m in data.get("data", [])]

    def chat(self, prompt: str, temperature: float = 0.2, max_tokens: int = 10000) -> str:
        if self.no_think and not prompt.lstrip().startswith("/no_think"):
            prompt = "/no_think\n" + prompt                    # Qwen3: tắt suy luận ẩn ngay trong prompt
        payload = {"model": self.model, "messages": [{"role": "user", "content": prompt}],
                   "temperature": temperature, "max_tokens": max_tokens}
        while True:
            body = dict(payload)
            if self.template_kwargs:
                body["chat_template_kwargs"] = {"enable_thinking": False}   # vLLM/SGLang: tắt thinking
            try:
                return self._chat_once(body)
            except ApiError as e:
                if self.template_kwargs and e.code in (400, 422):
                    self.template_kwargs = False             # máy chủ không nhận trường này: bỏ, giữ /no_think
                    continue
                raise

    def _chat_once(self, payload: dict) -> str:
        if self.stream:
            try:
                return self._request("POST", "/chat/completions", {**payload, "stream": True}, reader=self._read_stream)
            except ApiError as e:
                unsupported = e.code in (400, 415, 422) or str(e).startswith("Stream ended")
                if not unsupported:
                    raise                                 # 502/504 do máy chủ quá tải: giữ stream, để tầng trên thử lại
                self.stream = False                       # máy chủ không hỗ trợ stream: dùng request thường cho phiên này
        data = self._request("POST", "/chat/completions", payload)
        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as e:
            raise ApiError(f"Unexpected response shape: {str(data)[:300]}", fatal=True) from e

    def preflight(self) -> str | None:
        """Run once before the long pipeline. Returns None if OK, else a readable problem."""
        try:
            models = self.list_models()
        except ApiError as e:
            models, list_err = [], str(e)
        else:
            list_err = ""
            if models and self.model not in models:
                return (f"Model '{self.model}' is not in the server's model list. "
                        f"Available: {', '.join(models)}. Set FIT_MODEL to one of them.")
        try:
            self.chat("Reply with the single word: ok", temperature=0)
        except ApiError as e:
            hint = f"\n(/models also failed: {list_err})" if list_err else ""
            return f"Test chat call failed -> {e}{hint}"
        return None


def make_client() -> FitClient:
    key = os.environ.get("FIT_API_KEY", "").strip()
    if not key:
        sys.exit('FIT_API_KEY is not set. PowerShell:  $env:FIT_API_KEY = "<your key>"')
    return FitClient(os.getenv("FIT_BASE_URL", "").strip() or DEFAULT_BASE_URL,
                     os.getenv("FIT_MODEL", "").strip() or DEFAULT_MODEL, key)
