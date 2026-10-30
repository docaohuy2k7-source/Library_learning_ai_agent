"""Mine real usage (calls and identifiers) from a library's own tests, examples and tutorials."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from .models import SourceSet
from .util import iter_files

_CALL_RE = re.compile(r"([A-Za-z_]\w*)\s*(?:<[^<>;(){}]*>)?\s*\(")
_QUAL_CALL_RE = re.compile(r"([A-Za-z_]\w*)\s*(?:::|\.)\s*([A-Za-z_]\w*)\s*(?:<[^<>;(){}]*>)?\s*\(")
_TOKEN_RE = re.compile(r"[A-Za-z_]\w*")
_KEYWORDS = {"if", "for", "while", "switch", "return", "sizeof", "catch", "function", "def", "print", "assert",
             "super", "this", "self", "typeof", "new", "delete", "static_cast", "dynamic_cast", "const_cast",
             "reinterpret_cast", "decltype", "alignof", "with", "elif", "except", "lambda", "class",
             "main", "__init__"}   # entry-point names appear in nearly every test file: never evidence


@dataclass
class Usage:
    counts: Counter = field(default_factory=Counter)      # "name": calls; "q:scope.name": qualified calls;
                                                          # "tok:name": identifier count
    sites: dict = field(default_factory=lambda: defaultdict(list))   # name -> [(path, line, text)]

    def add_text(self, text: str, path: str = "", keep_sites: bool = True) -> None:
        for lineno, line in enumerate(text.splitlines(), 1):
            for m in _CALL_RE.finditer(line):
                n = m.group(1).lower()
                if n in _KEYWORDS:
                    continue
                self.counts[n] += 1
                if keep_sites and path and len(self.sites[n]) < 3:
                    self.sites[n].append((path, lineno, line.strip()[:160]))
            for m in _QUAL_CALL_RE.finditer(line):                  # ImGui::Begin(  json.dumps(
                q = f"q:{m.group(1).lower()}.{m.group(2).lower()}"
                self.counts[q] += 1
                if keep_sites and path and len(self.sites[q]) < 3:
                    self.sites[q].append((path, lineno, line.strip()[:160]))
            for tok in _TOKEN_RE.findall(line):
                key = "tok:" + tok.lower()
                self.counts[key] += 1
                if keep_sites and path and tok[:1].isupper() and len(self.sites[key]) < 3:
                    self.sites[key].append((path, lineno, line.strip()[:160]))

    def has_calls(self) -> bool:
        return any(not k.startswith(("tok:", "q:")) for k in self.counts)


def count_usage(text: str, counter: Counter) -> Counter:   # backwards-compatible helper
    Usage(counts=counter).add_text(text, keep_sites=False)
    return counter


class UsageMiner:
    """tests/ and examples/ are excluded from extraction but are the best evidence of real usage."""
    DIRS = {"tests", "test", "_tests", "examples", "example", "samples", "demo", "demos", "docs"}
    EXTS = {"python": (".py", ".rst", ".md"), "cpp": (".cpp", ".cc", ".cxx", ".h", ".hpp", ".md", ".rst"),
            "javascript": (".js", ".mjs", ".ts", ".md"), "java": (".java", ".md")}
    PRUNE = {".git", "node_modules"}

    def mine(self, root: Path, language: str, max_files: int = 400, max_bytes: int = 400_000) -> Usage:
        """Every tests/examples/docs file anywhere under root."""
        root = Path(root)
        files = (f for f in iter_files(root, self.EXTS.get(language, ()), ignore_dirs=self.PRUNE)
                 if set(f.relative_to(root).parts[:-1]) & self.DIRS)
        return self._read(files, root, max_files, max_bytes)

    def mine_paths(self, paths: Iterable[Path], root: Path, language: str, max_files: int = 400,
                   max_bytes: int = 400_000) -> Usage:
        """Only the given files/directories."""
        exts = self.EXTS.get(language, ())

        def files():
            for p in paths:
                if p.is_symlink():
                    continue
                if p.is_dir():
                    yield from iter_files(p, exts, ignore_dirs=self.PRUNE)
                elif p.suffix in exts:
                    yield p
        return self._read(files(), Path(root), max_files, max_bytes)

    def mine_for(self, src: SourceSet) -> Usage:
        """Scope mining to the library's own tests/examples, never a shared parent directory."""
        root = Path(src.source_root or "")
        if not src.source_root or not root.is_dir():
            return Usage()
        if src.is_stdlib:   # CPython keeps a module's tests in Lib/test/test_<name>[.py|/]
            top = src.library.split(".")[0]
            return self.mine_paths(sorted((root / "test").glob(f"test_{top}*")), root, src.language)
        installed = src.provenance == "installed_distribution" or bool({"site-packages", "dist-packages"} & set(root.parts))
        if installed and src.api_root and Path(src.api_root).resolve() != root.resolve():
            api = Path(src.api_root)   # site-packages: look only inside the package itself
            return self.mine(api, src.language) if api.is_dir() else Usage()
        return self.mine(root, src.language)

    @staticmethod
    def _read(files: Iterable[Path], root: Path, max_files: int, max_bytes: int) -> Usage:
        usage, n = Usage(), 0
        for f in files:
            if n >= max_files:
                break
            try:
                if f.stat().st_size > max_bytes:
                    continue
                usage.add_text(f.read_text(encoding="utf-8", errors="replace"), f.relative_to(root).as_posix())
                n += 1
            except (OSError, ValueError):
                continue
        return usage
