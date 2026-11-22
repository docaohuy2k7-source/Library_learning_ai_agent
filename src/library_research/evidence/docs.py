"""Attach documentation excerpts to API records as evidence, one page at a time."""
from __future__ import annotations

import re
import zlib
from collections import Counter

from ..models import ApiRecord, Evidence
from ..net import HttpClient
from ..util import short_name


class DocEnricher:
    """Match documentation sentences to API records.

    Matching: qualified name (module.Class.method / ns::fn) or scoped name (Class.method) always;
    bare call syntax `name(` or a CamelCase class name only when the short name is unique among the
    extracted records and is not a generic verb. Sentences that mention many APIs are rejected.
    A description is never overwritten: docs only fill an empty purpose, and every excerpt is kept
    as Evidence carrying the exact page URL and nearest heading it came from.
    """
    GENERIC = {"get", "set", "run", "open", "close", "read", "write", "add", "remove", "update", "create",
               "delete", "find", "load", "save", "start", "stop", "init", "new", "make", "call", "apply",
               "check", "parse", "list", "put", "send", "main", "test", "size", "data", "value", "name",
               "reset", "clear", "next", "connect", "execute", "process", "handle", "build", "format"}

    def __init__(self, min_length: int = 20, max_length: int = 240, max_names: int = 2, max_per_record: int = 3):
        self.min_length, self.max_length = min_length, max_length
        self.max_names, self.max_per_record = max_names, max_per_record

    def _patterns(self, r: ApiRecord, unique_short: bool) -> list[re.Pattern]:
        scoped = re.escape(r.name).replace(r"\.", r"(?:\.|::)").replace("::", r"(?:\.|::)")
        pats = [re.compile(rf"(?<![\w.:]){re.escape(r.module)}(?:\.|::){scoped}\b")] if r.module else []
        if r.parent or "." in r.name or "::" in r.name:
            pats.append(re.compile(rf"(?<![\w.:]){scoped}\b"))
        short = short_name(r.name)
        if unique_short and short.lower() not in self.GENERIC and len(short) >= 4:
            if r.kind in ("class", "enum") and short[0].isupper():
                pats.append(re.compile(rf"(?<![\w.:]){re.escape(short)}\b"))
            elif not r.parent:
                pats.append(re.compile(rf"(?<![\w.:]){re.escape(short)}\s*\("))
        return pats

    @staticmethod
    def _sentences(text: str, min_len: int, max_len: int) -> list[tuple[str, str]]:
        """(sentence, nearest heading) pairs."""
        out, heading = [], ""
        for line in text.splitlines():
            line = line.strip().lstrip("#").strip()
            if not line:
                continue
            if len(line) < 80 and not line.endswith((".", ":", ";", "!", "?")):
                heading = line[:120]
            for s in re.split(r"(?<=[.!?])\s+", line):
                s = s.strip()
                if min_len <= len(s) <= max_len:
                    out.append((s, heading))
        return out

    def enrich_page(self, records: list[ApiRecord], text: str, source_type: str, url: str = "",
                    version_match: str = "unknown", revision: str = "") -> int:
        """Attach matches from one page. Returns how many records matched."""
        shorts = Counter(short_name(r.name).lower() for r in records)
        crowd = [(s, h, len(set(re.findall(r"[A-Za-z_]\w*", s.lower())) & set(shorts)))
                 for s, h in self._sentences(text, self.min_length, self.max_length)]
        hits = 0
        for r in records:
            pats = self._patterns(r, shorts[short_name(r.name).lower()] == 1)
            if not pats:
                continue
            matches = sorted((c, len(s), s, h) for s, h, c in crowd
                             if c <= self.max_names and any(p.search(s) for p in pats))
            for _, _, s, h in matches[: self.max_per_record]:
                r.evidence.append(Evidence(source_type, excerpt=s, source_url=url, location=h,
                                           api_id=r.api_id, revision=revision, version_match=version_match))
            if matches:
                hits += 1
                if not r.purpose:
                    r.purpose, r.purpose_origin = matches[0][2], source_type
                if source_type == "official_docs":
                    r.confidence = max(r.confidence, 0.85 if version_match != "mismatch" else 0.6)
                    if url and not r.doc_url:
                        r.doc_url = url
        return hits

    def enrich(self, records: list[ApiRecord], official_doc_text: str, official_doc_url: str = "") -> list[ApiRecord]:
        """Backwards-compatible single-page call; the caller vouches that the URL is official."""
        self.enrich_page(records, official_doc_text, "official_docs" if official_doc_url else "supplied_docs",
                         official_doc_url)
        return records


def fetch_sphinx_inventory(client: HttpClient, base_url: str) -> dict[str, str]:
    """Parse Sphinx objects.inv -> {qualified python name: url}."""
    base = base_url.rstrip("/") + "/"
    raw = client.get(base + "objects.inv", "application/octet-stream")
    pos = 0
    for _ in range(4):
        pos = raw.index(b"\n", pos) + 1
    out = {}
    for line in zlib.decompress(raw[pos:]).decode("utf-8", "replace").splitlines():
        m = re.match(r"^(.+?)\s+py:(\S+)\s+-?\d+\s+(\S+)\s+", line)
        if m:
            out[m.group(1)] = base + m.group(3).replace("$", m.group(1))
    return out
