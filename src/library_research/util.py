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
