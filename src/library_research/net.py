"""HTTP access with the module's network trust rules.

* http/https only; private, loopback and link-local targets are refused (re-checked on every redirect)
* responses are size-capped
* the GitHub token is sent only to api.github.com (exact host) and never across a redirect
Known gap: DNS rebinding between check and connect; run inside a network-restricted sandbox.
"""
from __future__ import annotations

import html
import ipaddress
import json
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

USER_AGENT = "library-research-module/3.1"


class UnsafeURLError(ValueError):
    pass


class RateLimitError(RuntimeError):
    def __init__(self, url: str, reset_epoch: Optional[int]):
        when = time.strftime("%H:%M:%S UTC", time.gmtime(reset_epoch)) if reset_epoch else "unknown"
        super().__init__(f"Rate limited by {urllib.parse.urlparse(url).hostname}; resets at {when}. "
                         "Set GITHUB_TOKEN for higher limits.")
        self.reset_epoch = reset_epoch


def check_url(url: str) -> None:
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise UnsafeURLError(f"Blocked URL (only http/https allowed): {url}")
    try:
        infos = socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == "https" else 80))
    except socket.gaierror as exc:
        raise RuntimeError(f"Could not resolve {p.hostname}: {exc}") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
                or ip.is_multicast or ip.is_unspecified):
            raise UnsafeURLError(f"Blocked internal address: {url}")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:   # never carry credentials into another request
            new.headers.pop("Authorization", None)
            new.unredirected_hdrs.pop("Authorization", None)
        return new


class HttpClient:
    TOKEN_HOSTS = {"api.github.com"}

    def __init__(self, timeout: int = 15, token: Optional[str] = None,
                 max_bytes: int = 5_000_000, retries: int = 2, max_wait: int = 30):
        self.timeout, self.max_bytes, self.retries, self.max_wait = timeout, max_bytes, retries, max_wait
        self.token = token or os.getenv("GITHUB_TOKEN")
        self._opener = urllib.request.build_opener(_SafeRedirect)

    def build_request(self, url: str, accept: str) -> urllib.request.Request:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
        if self.token and urllib.parse.urlparse(url).hostname in self.TOKEN_HOSTS:   # exact host match
            req.add_unredirected_header("Authorization", f"Bearer {self.token}")
        return req

    def get(self, url: str, accept: str = "text/html,application/json,*/*") -> bytes:
        check_url(url)
        req = self.build_request(url, accept)
        for attempt in range(self.retries + 1):
            try:
                with self._opener.open(req, timeout=self.timeout) as resp:
                    data = resp.read(self.max_bytes + 1)
                if len(data) > self.max_bytes:
                    raise RuntimeError(f"Response from {url} exceeds {self.max_bytes} bytes")
                return data
            except urllib.error.HTTPError as exc:
                hdr = exc.headers or {}
                if exc.code in (403, 429) and str(hdr.get("X-RateLimit-Remaining", "")) == "0":
                    reset = int(hdr.get("X-RateLimit-Reset", "0") or 0) or None
                    wait = (reset - time.time()) if reset else None
                    if wait is not None and 0 < wait <= self.max_wait and attempt < self.retries:
                        time.sleep(wait + 1)
                        continue
                    raise RateLimitError(url, reset) from exc
                if exc.code in (429, 502, 503, 504) and attempt < self.retries:
                    try:
                        wait = int(hdr.get("Retry-After", 2 ** attempt))
                    except ValueError:
                        wait = 2 ** attempt
                    if wait <= self.max_wait:
                        time.sleep(wait)
                        continue
                raise RuntimeError(f"HTTP {exc.code} for {url}") from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                raise RuntimeError(f"Could not fetch {url}: {exc}") from exc
        raise RuntimeError(f"Could not fetch {url}")

    def get_json(self, url: str) -> Any:
        try:
            return json.loads(self.get(url, "application/json"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise RuntimeError(f"Invalid JSON returned by {url}") from exc

    def fetch_text(self, url: str) -> str:
        raw = self.get(url).decode("utf-8", errors="replace")
        if url.lower().split("?", 1)[0].endswith((".md", ".markdown", ".rst", ".txt")):
            return raw
        raw = re.sub(r"(?is)<(script|style|noscript|nav|header|footer)\b.*?</\1>", " ", raw)
        raw = re.sub(r"(?i)<br\s*/?>|</?(p|div|li|h[1-6]|section|article|tr|pre|dt|dd)\b[^>]*>", "\n", raw)
        raw = html.unescape(re.sub(r"<[^>]+>", " ", raw))
        raw = re.sub(r"[ \t\r\f\v]+", " ", raw)
        return re.sub(r"\n\s*\n+", "\n", raw).strip()
