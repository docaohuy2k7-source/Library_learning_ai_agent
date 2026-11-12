"""HTTP client for the faculty FIT API (OpenAI-compatible /chat/completions)."""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

FIT_BASE_URL = os.getenv("FIT_BASE_URL", "https://api-fit.hcmus.edu.vn/v1")
FIT_MODEL = os.getenv("FIT_MODEL", "Qwen-27B")


class ApiError(RuntimeError):
    """HTTP/API failure. `fatal` = retrying the same request cannot help (401/403/404...)."""
    def __init__(self, msg: str, fatal: bool = False):
        super().__init__(msg)
        self.fatal = fatal


class FitClient:
    def __init__(self, base_url: str, model: str, api_key: str, timeout: int = 180):
        self.base = base_url.rstrip("/")
        self.model, self.api_key, self.timeout = model, api_key.strip(), timeout

    RETRY_CODES = (429, 502, 503, 504)

    def _request(self, method: str, path: str, payload: dict | None = None,
                 attempts: int = 3) -> dict:
        data = json.dumps(payload).encode() if payload is not None else None
        for attempt in range(1, attempts + 1):
            req = urllib.request.Request(self.base + path, data=data, method=method, headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "Mozilla/5.0 (library-learning-agent)",
                "Authorization": f"Bearer {self.api_key}",
            })
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.load(resp)
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "replace")[:500]
                if e.code in self.RETRY_CODES and attempt < attempts:
                    time.sleep(3 * attempt)            # server busy/down: wait, then retry
                    continue
                raise ApiError(f"HTTP {e.code} on {method} {path}: {body}",
                               fatal=e.code in (400, 401, 403, 404, 422)) from e
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt < attempts:
                    time.sleep(3 * attempt)
                    continue
                raise ApiError(f"Network error on {method} {path}: {e}") from e
            except json.JSONDecodeError as e:
                raise ApiError(f"Non-JSON response on {method} {path}", fatal=True) from e

    def list_models(self) -> list[str]:
        data = self._request("GET", "/models")
        return [m.get("id", "") for m in data.get("data", [])]

    def chat(self, prompt: str, temperature: float = 0.2) -> str:
        data = self._request("POST", "/chat/completions", {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature,
            "max_tokens": 10000,
        })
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
    return FitClient(FIT_BASE_URL, FIT_MODEL, key)
