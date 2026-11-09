"""On-disk cache of research *analysis* (extraction + documentation + usage), so a library is analysed once.

What is cached: everything `research()` computes before ranking - the extracted records with their
documentation evidence, the mined usage, coverage and the analysis-stage limitations. Ranking options
(`limit`, `min_evidence`, `include_deprecated`, `include`, `exclude`) are *not* part of the key: the ranker
re-runs on every call (well under a second), so asking for 40 APIs after asking for 20 is still a hit.

When an entry is valid - the key is the exact identity of everything the analysis depends on:
* the source: git URL + commit (resolved with `git ls-remote` *before* cloning, so a hit needs no clone),
  or for installed packages / local directories the path, version and a fingerprint of every file's size
  and modification time (an edited file means a miss);
* every analysis input: doc URLs/text, tutorial URLs/text, trusted hosts, docs_base_url, url template,
  requested version;
* the code of this package itself (a hash of its .py files), so changing an extractor or the miner can
  never serve results computed by the old code.
Entries that depend on fetched web pages expire after `url_ttl` seconds (default 7 days); runs in which a
fetch failed are not stored at all. Everything else never goes stale, because a commit never changes.

Storage: one gzip-compressed JSON file per entry, written atomically (temp file + os.replace), never
pickle, so a damaged or tampered file can only cause a miss, not code execution. Location:
$LIBRARY_RESEARCH_CACHE_DIR, else the platform cache directory (~/.cache/library_research,
%LOCALAPPDATA%/library_research/cache, ~/Library/Caches/library_research). Set
LIBRARY_RESEARCH_CACHE=0 to disable it, or pass `cache=None` to LibraryResearcher.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

CACHE_SCHEMA = 1
_OFF = {"0", "off", "false", "no", "disable", "disabled"}
_CODE_HASH: Optional[str] = None


def code_fingerprint() -> str:
    """sha256 over this package's source files: any code change invalidates every entry."""
    global _CODE_HASH
    if _CODE_HASH is None:
        h = hashlib.sha256()
        pkg = Path(__file__).resolve().parent
        for f in sorted(pkg.rglob("*.py")):
            h.update(f.relative_to(pkg).as_posix().encode())
            h.update(f.read_bytes())
        _CODE_HASH = h.hexdigest()[:16]
    return _CODE_HASH


def tree_fingerprint(root: Path, prune: frozenset = frozenset({".git", "node_modules", "__pycache__", ".tox",
                                                              ".venv", "venv", "build", "dist"}),
                     max_files: int = 200_000) -> Optional[str]:
    """Hash of (relative path, size, mtime) of every file under root, without following symlinks.

    Returns None for trees larger than max_files (not worth caching by fingerprint)."""
    root = Path(root)
    if not root.exists():
        return None
    h = hashlib.sha256()
    if root.is_file():
        st = root.stat()
        h.update(f"{root.name}\0{st.st_size}\0{st.st_mtime_ns}".encode())
        return h.hexdigest()[:24]
    n = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in prune)
        here = Path(dirpath)
        for name in sorted(filenames):
            p = here / name
            try:
                st = p.lstat()
            except OSError:
                continue
            n += 1
            if n > max_files:
                return None
            h.update(f"{p.relative_to(root).as_posix()}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
    return h.hexdigest()[:24]


def default_cache_dir() -> Path:
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "library_research" / "cache"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "library_research"
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "library_research"


class ResearchCache:
    def __init__(self, directory: Optional[str] = None, url_ttl: int = 7 * 24 * 3600, max_entries: int = 100):
        self.directory = Path(directory) if directory else default_cache_dir()
        self.url_ttl, self.max_entries = url_ttl, max_entries
        self.last_error = ""

    @classmethod
    def from_env(cls) -> Optional["ResearchCache"]:
        """The default cache, or None when LIBRARY_RESEARCH_CACHE disables it."""
        if os.environ.get("LIBRARY_RESEARCH_CACHE", "").strip().lower() in _OFF:
            return None
        return cls(os.environ.get("LIBRARY_RESEARCH_CACHE_DIR") or None)

    # ---- keys ----------------------------------------------------------------------------
    @staticmethod
    def key_parts(**parts: Any) -> dict[str, Any]:
        from . import __version__
        return {"schema": CACHE_SCHEMA, "module_version": __version__, "code": code_fingerprint(), **parts}

    @staticmethod
    def key(parts: dict[str, Any]) -> str:
        blob = json.dumps(parts, sort_keys=True, ensure_ascii=True, default=str)
        return hashlib.sha256(blob.encode()).hexdigest()

    def _path(self, key: str) -> Path:
        return self.directory / key[:2] / f"{key}.json.gz"

    # ---- read / write --------------------------------------------------------------------
    def load(self, parts: dict[str, Any]) -> Optional[dict[str, Any]]:
        """The stored analysis for these key parts, or None (miss, expired, unreadable)."""
        path = self._path(self.key(parts))
        try:
            with gzip.open(path, "rt", encoding="utf-8") as f:
                entry = json.load(f)
        except FileNotFoundError:
            return None
        except (OSError, ValueError, EOFError) as exc:
            self.last_error = f"unreadable cache entry {path.name}: {exc}"
            self._discard(path)
            return None
        if not isinstance(entry, dict) or entry.get("schema") != CACHE_SCHEMA or \
                json.loads(json.dumps(entry.get("key"), default=str)) != json.loads(json.dumps(parts, default=str)):
            self._discard(path)
            return None
        if entry.get("uses_urls") and time.time() - float(entry.get("created", 0)) > self.url_ttl:
            self._discard(path)
            return None
        analysis = entry.get("analysis")
        if not isinstance(analysis, dict):
            return None
        try:
            os.utime(path)          # least-recently-used entries are pruned first
        except OSError:
            pass
        return analysis

    def store(self, parts: dict[str, Any], analysis: dict[str, Any], uses_urls: bool) -> bool:
        path = self._path(self.key(parts))
        entry = {"schema": CACHE_SCHEMA, "created": time.time(), "uses_urls": uses_urls, "key": parts,
                 "analysis": analysis}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".gz", dir=path.parent)
            try:
                with os.fdopen(fd, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=6) as gz:
                    gz.write(json.dumps(entry, ensure_ascii=False, default=str).encode("utf-8"))
                os.replace(tmp, path)
            except BaseException:
                self._discard(Path(tmp))
                raise
        except (OSError, TypeError, ValueError) as exc:
            self.last_error = f"could not write cache entry: {exc}"
            return False
        try:
            self._prune()
        except OSError:
            pass
        return True

    def entries(self) -> list[Path]:
        if not self.directory.is_dir():
            return []
        return [p for p in self.directory.glob("??/*.json.gz") if p.is_file() and not p.is_symlink()]

    def clear(self) -> int:
        """Delete every entry (and temp files left by an interrupted write); returns the number of entries."""
        n = 0
        for p in self.entries():
            n += self._discard(p)
        if self.directory.is_dir():
            for p in self.directory.glob("??/.tmp-*"):
                self._discard(p)
        return n

    def _prune(self) -> None:
        files = self.entries()
        if len(files) <= self.max_entries:
            return
        def mtime(p: Path) -> float:
            try:
                return p.stat().st_mtime
            except OSError:
                return 0.0
        files.sort(key=mtime)
        for p in files[: len(files) - self.max_entries]:
            self._discard(p)

    @staticmethod
    def _discard(path: Path) -> bool:
        try:
            path.unlink()
            return True
        except OSError:
            return False
