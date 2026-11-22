"""Shared helpers: language names, version comparison and symlink-safe file access."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterable, Iterator, Optional

SEP = {"python": ".", "javascript": ".", "java": ".", "cpp": "::"}
LANG_ALIASES = {"c++": "cpp", "cxx": "cpp", "cc": "cpp", "c": "cpp", "py": "python", "python3": "python",
                "js": "javascript", "node": "javascript", "nodejs": "javascript"}
GITHUB_LANG = {"cpp": "C++", "python": "Python", "javascript": "JavaScript", "java": "Java"}
GH_REPO_RE = re.compile(r"github\.com[/:]([\w.\-]+)/([\w.\-]+?)(?:\.git)?(?:[/#?]|$)")

IGNORED_DIRS = frozenset({
    ".git", ".github", "__pycache__", "tests", "test", "_tests", "testing", "docs", "doc", "examples", "example",
    "samples", "benchmarks", "benchmark", "bench", "build", "dist", "venv", ".venv", "site-packages",
    "node_modules", "target", "third_party", "thirdparty", "vendor", "extern", "external", "scripts", "tools",
    "fuzz", "cmake"})


def normalize_language(language: str) -> str:
    lang = language.strip().lower()
    return LANG_ALIASES.get(lang, lang)


def short_name(name: str) -> str:
    return re.split(r"\.|::", name)[-1]


def normalize_version(v: str) -> str:
    parts = v.strip().lstrip("vV").split(".")
    while len(parts) > 1 and parts[-1] == "0":
        parts.pop()
    return ".".join(parts)


def versions_equal(a: str, b: str) -> bool:
    """1.2 == 1.2.0 and v2 == 2.0, but 1.2 != 1.20."""
    try:
        from packaging.version import Version
        return Version(a.strip().lstrip("vV")) == Version(b.strip().lstrip("vV"))
    except Exception:
        return normalize_version(a) == normalize_version(b)


def is_ignored(path: Path, root: Path, extra: Iterable[str] = ()) -> bool:
    """Compare against the path *relative to root*, so a checkout under /tmp/test/ still works."""
    try:
        parts = path.relative_to(root).parts[:-1]
    except ValueError:
        return False
    banned = IGNORED_DIRS | set(extra)
    return any(p in banned or p.endswith(".egg-info") for p in parts)


def is_inside(path: Path, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (ValueError, OSError):
        return False


def iter_files(root: Path, suffixes: Iterable[str], *, ignore_dirs: Iterable[str] = IGNORED_DIRS,
               skipped: Optional[list[str]] = None) -> Iterator[Path]:
    """Yield regular files under `root` with one of `suffixes`, in sorted order.

    Never follows symlinks: symlinked files and directories are skipped (and listed in `skipped`),
    so a hostile checkout cannot make the extractor read files outside itself.
    """
    root, wanted, ignore = Path(root), tuple(suffixes), frozenset(ignore_dirs)
    if root.is_symlink():
        if skipped is not None:
            skipped.append(root.name + "/")
        return
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(dirpath)
        keep = []
        for name in sorted(dirnames):
            if (here / name).is_symlink():
                if skipped is not None:
                    skipped.append((here / name).relative_to(root).as_posix() + "/")
            elif name not in ignore and not name.endswith(".egg-info"):
                keep.append(name)
        dirnames[:] = keep
        for name in sorted(filenames):
            path = here / name
            if path.suffix not in wanted:
                continue
            if path.is_symlink():
                if skipped is not None:
                    skipped.append(path.relative_to(root).as_posix())
                continue
            if path.is_file():
                yield path


def safe_read_text(path: Path, root: Optional[Path] = None, limit: int = 2_000_000) -> str:
    """Read a text file, refusing symlinks, files outside `root`, and oversized files."""
    path = Path(path)
    try:
        if path.is_symlink() or not path.is_file():
            return ""
        if root is not None and not is_inside(path, root):
            return ""
        if path.stat().st_size > limit:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


# ---------------------------------------------------------------------------------------------- TOML
try:  # Python 3.11+
    import tomllib as _tomllib
except ImportError:  # pragma: no cover - Python 3.9 / 3.10
    _tomllib = None

_TOML_KEY = re.compile(r'^\s*("[^"]+"|\'[^\']+\'|[A-Za-z0-9_\-.]+)\s*=\s*(.*)$')


def _toml_value(raw: str):
    raw = raw.strip()
    if raw[:3] in ('"""', "'''"):
        return raw[3:].split(raw[:3])[0]
    if raw[:1] in ('"', "'"):
        q = raw[0]
        m = re.match(rf"{q}((?:\\.|[^{q}\\])*){q}", raw)
        return m.group(1).encode().decode("unicode_escape") if m and q == '"' else (m.group(1) if m else "")
    if raw.startswith("["):
        return [_toml_value(x) for x in re.findall(r'"(?:\\.|[^"\\])*"|\'[^\']*\'|[^,\[\]\s]+', raw[1:raw.rfind("]")])
                if x.strip()]
    if raw.startswith("{"):
        out = {}
        for part in re.findall(r'([\w\-."]+)\s*=\s*("(?:\\.|[^"\\])*"|\'[^\']*\'|[^,}]+)', raw):
            out[part[0].strip('"')] = _toml_value(part[1])
        return out
    raw = raw.split("#", 1)[0].strip()
    if raw in ("true", "false"):
        return raw == "true"
    try:
        return int(raw) if re.fullmatch(r"[+-]?\d+", raw) else float(raw)
    except ValueError:
        return raw


def load_toml(text: str) -> dict:
    """tomllib when available; otherwise a small reader for the parts of pyproject.toml / Cargo.toml research needs
    (tables, strings, numbers, booleans, string arrays even over several lines, simple inline tables)."""
    if not text:
        return {}
    if _tomllib is not None:
        try:
            return _tomllib.loads(text)
        except ValueError:
            return {}
    data: dict = {}
    table = data
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        if not line or line.startswith("#"):
            continue
        h = re.match(r"^\[\[?\s*([^\]]+?)\s*\]\]?\s*(#.*)?$", line)
        if h:
            table = data
            for part in [p.strip().strip('"') for p in h.group(1).split(".")]:
                nxt = table.setdefault(part, {})
                table = nxt if isinstance(nxt, dict) else {}
            continue
        m = _TOML_KEY.match(line)
        if not m:
            continue
        key, raw = m.group(1).strip("\"'"), m.group(2)
        if raw.lstrip().startswith("[") and raw.count("[") > raw.count("]"):
            while i < len(lines) and raw.count("[") > raw.count("]"):     # a multi-line array
                raw += " " + lines[i].split("#", 1)[0].strip()
                i += 1
        if raw.lstrip()[:3] in ('"""', "'''") and raw.count(raw.lstrip()[:3]) < 2:
            q = raw.lstrip()[:3]
            while i < len(lines) and q not in lines[i]:
                raw += "\n" + lines[i]
                i += 1
            raw += "\n" + (lines[i] if i < len(lines) else "")
            i += 1
        target = table
        parts = key.split(".")
        for part in parts[:-1]:
            target = target.setdefault(part, {})
        target[parts[-1]] = _toml_value(raw)
    return data
