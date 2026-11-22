"""Which documentation hosts count as official, and whether a page matches the analysed version."""
from __future__ import annotations

import re
import urllib.parse
from typing import Iterable, Optional

from ..util import GH_REPO_RE, versions_equal


def trusted_hosts_from_urls(urls: Iterable[str]) -> list[str]:
    """Turn project URLs into trust entries: "host", or "host/path-prefix" on shared hosts."""
    out: list[str] = []
    for url in urls:
        url = (url or "").removeprefix("git+")
        p = urllib.parse.urlparse(url)
        host = (p.hostname or "").lower()
        if p.scheme not in ("http", "https") or not host:
            continue
        m = GH_REPO_RE.search(url)
        if m:
            owner, repo = m.group(1), m.group(2)
            pages = f"{owner.lower()}.github.io"
            out += [f"github.com/{owner}/{repo}", f"raw.githubusercontent.com/{owner}/{repo}",
                    pages if repo.lower() == pages else f"{pages}/{repo}"]
        elif host in ("pypi.org", "www.npmjs.com", "npmjs.com"):
            continue   # registry pages are not documentation
        elif host in ("gitlab.com", "bitbucket.org", "readthedocs.io"):
            parts = [x for x in p.path.split("/") if x]
            if parts:
                out.append(f"{host}/{parts[0]}")
        elif host.endswith(".github.io"):
            parts = [x for x in p.path.split("/") if x]
            out.append(f"{host}/{parts[0]}" if parts else host)
        else:
            out.append(host)
    return sorted(set(out))


def is_trusted_doc(url: str, trusted: Iterable[str]) -> bool:
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https"):
        return False
    host, path = (p.hostname or "").lower(), p.path or "/"
    for entry in trusted:
        t_host, _, prefix = entry.lower().partition("/")
        if prefix:
            if host == t_host and (path.rstrip("/") + "/").startswith("/" + prefix.rstrip("/") + "/"):
                return True
        elif host == t_host or host.endswith("." + t_host):
            return True
    return False


def doc_version_match(url: str, version: Optional[str]) -> str:
    """exact: the URL names the version; mismatch: it names a different one; unknown otherwise."""
    if not version:
        return "unknown"
    v = re.escape(version.lstrip("vV"))
    if re.search(rf"(?<![\d.]){v}(?![\d])", url):
        return "exact"
    m = re.search(r"/v?(\d+\.\d+(?:\.\d+)?)(?:/|$)", urllib.parse.urlparse(url).path)
    if m and not versions_equal(m.group(1), version) and not version.lstrip("vV").startswith(m.group(1) + "."):
        return "mismatch"
    return "unknown"
