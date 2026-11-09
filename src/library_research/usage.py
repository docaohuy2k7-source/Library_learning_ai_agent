"""Mine real usage (calls, attribute access, identifiers) from a library's docs, examples and tests.

Two kinds of source, kept apart because they mean different things:
* doc  = README, docs/, tutorials, examples, notebooks: what users are *taught* to write.
* test = the library's own test suite: what maintainers exercise. Tests over-represent internals and test
         helpers, so the ranker gives them a smaller share of the usage signal.
Every key is counted at most PER_FILE_CAP times per file in `doc`/`test`, so one long page or one
exhaustive test file cannot decide what matters. Raw totals are kept in `counts`.

All file access goes through `safe_read_text` and a walk that never follows symlinks.
"""
from __future__ import annotations

import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from .models import SourceSet
from .util import iter_files, safe_read_text

_CALL_RE = re.compile(r"([A-Za-z_$][\w$]*)\s*(?:<[^<>;(){}]*>)?\s*\(")
_TOKEN_RE = re.compile(r"[A-Za-z_]\w*")
_RECV_RE = re.compile(r"([A-Za-z_$][\w$]*)\s*(?:\.|->|::)$")
_IMPORT_AS_RE = re.compile(r"(?m)^\s*import\s+([\w.]+)\s+as\s+(\w+)"                       # import pandas as pd
                           r"|import\s+(?:\*\s+as\s+)?([\w$]+)\s+from\s+['\"]([\w@/.\-]+)"  # import dayjs from 'dayjs'
                           r"|(?:const|let|var)\s+([\w$]+)\s*=\s*require\(\s*['\"]([\w@/.\-]+)")
_ATTR_RE = re.compile(r"(?:\.|->)([A-Za-z_]\w*)\b(?!\s*[(<])")   # df.loc[...], obj.shape
# URLs and e-mail addresses are not code: "github.com" must not count as a `.com` attribute access
_URL_RE = re.compile(r"\b(?:[a-z][\w+.\-]*://|www\.)\S+|[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+", re.I)
# quoted file names ('data.csv', "out.json") are not attribute accesses either
_QUOTED_RE = re.compile(r'"(?:[^"\\\n]|\\.)*"|\'[^\'\s]*\'')
_NOT_ATTRS = frozenset({"com", "org", "net", "io", "edu", "gov", "html", "htm", "md", "rst", "txt", "csv", "py", "js",
                        "png", "jpg", "jpeg", "svg", "gif", "pdf", "zip", "gz", "bz2", "xz", "tar", "xml", "yaml",
                        "yml", "toml", "ini", "cfg", "xlsx", "xls", "parquet", "pkl", "pickle", "feather", "h5",
                        "whl", "exe", "dll", "ipynb", "cpp", "hpp", "java"})
_ROOT_DOC_SKIP = re.compile(r"change|history|news|release|contribut|licen[cs]e|author|notice|security|conduct|"
                            r"governance|maintain|funding|design|roadmap|todo|copying|thanks|credits", re.I)
_KEYWORDS = {"if", "for", "while", "switch", "return", "sizeof", "catch", "function", "def", "assert",
             "super", "this", "self", "typeof", "new", "delete", "static_cast", "dynamic_cast", "const_cast",
             "reinterpret_cast", "decltype", "alignof", "with", "elif", "except", "lambda", "class",
             "main", "__init__"}   # entry-point names: present in nearly every test file, never evidence


@dataclass
class Usage:
    """Usage evidence. Keys (lower-cased unless noted):

    "name"            any call `name(`
    "mcall:name"      method call `x.name(` / `x->name(`
    "fcall:name"      bare call `name(` (after `from pandas import read_csv`)
    "qcall:recv.name" call on a receiver or namespace: `pd.read_csv(`, `requests.get(`, `fmt::format(`
    "attr:name"       attribute access `x.name` that is not a call (`df.loc[...]`, `df.shape`)
    "tok:name"        any identifier
    "ccall:Name" / "ctok:Name"   case-sensitive calls / identifiers starting with a capital letter, used for
                      classes so `Index` is not credited with every use of the word "index".
    """
    counts: Counter = field(default_factory=Counter)        # raw totals (doc + test), uncapped
    sites: dict = field(default_factory=lambda: defaultdict(list))   # key -> [(path, line, text, source)]
    doc: Counter = field(default_factory=Counter)           # per-file-capped counts from docs/examples
    test: Counter = field(default_factory=Counter)          # per-file-capped counts from tests
    files: dict = field(default_factory=dict)               # files found/read per source
    aliases: dict = field(default_factory=lambda: defaultdict(Counter))   # package -> {import alias: n}

    PER_FILE_CAP = 3
    MAX_SITES = 3

    def receivers(self, package: str) -> set[str]:
        """Names a package is called through: itself plus its most common import aliases (pd, np, ...)."""
        package = package.lower()
        return {package} | {a for a, _ in self.aliases.get(package, Counter()).most_common(3)}

    def add_text(self, text: str, path: str = "", keep_sites: bool = True, source: str = "doc") -> None:
        local: Counter = Counter()
        self._scan(text, path if keep_sites else "", source, local)
        bucket = self.test if source == "test" else self.doc
        for k, v in local.items():
            self.counts[k] += v
            bucket[k] += min(v, self.PER_FILE_CAP)

    def _site(self, key: str, path: str, lineno: int, text: str, source: str) -> None:
        lst = self.sites[key]
        if len(lst) < self.MAX_SITES:
            lst.append((path, lineno, text, source))
        elif source == "doc" and any(s[3] != "doc" for s in lst):   # a tutorial line beats a test line
            lst[next(i for i, s in enumerate(lst) if s[3] != "doc")] = (path, lineno, text, source)
        lst.sort(key=lambda s: s[3] != "doc")

    def _scan(self, text: str, path: str, source: str, bucket: Counter) -> None:
        for m in _IMPORT_AS_RE.finditer(text):
            if m.group(1):
                pkg, alias = m.group(1), m.group(2)
            elif m.group(4):
                pkg, alias = m.group(4), m.group(3)
            else:
                pkg, alias = m.group(6), m.group(5)
            pkg = pkg.split("/")[0].split(".")[0].lower()   # ./relative and @scope paths give no package
            if pkg and alias:
                self.aliases[pkg][alias.lower()] += 1

        def hit(key: str, lineno: int, snippet: str) -> None:
            bucket[key] += 1
            if path:
                self._site(key, path, lineno, snippet, source)

        for lineno, line in enumerate(text.splitlines(), 1):
            snippet = line.strip()[:160]
            code = _URL_RE.sub(" ", line) if ("://" in line or "@" in line or "www." in line) else line
            for m in _CALL_RE.finditer(code):
                raw = m.group(1)
                n = raw.lower()
                if n in _KEYWORDS:
                    continue
                hit(n, lineno, snippet)
                before = code[:m.start()].rstrip()
                recv = _RECV_RE.search(before) if before.endswith((".", "->", "::")) else None
                if before.endswith((".", "->")):
                    hit("mcall:" + n, lineno, snippet)
                elif not before.endswith("::"):
                    hit("fcall:" + n, lineno, snippet)
                if recv:
                    hit(f"qcall:{recv.group(1).lower()}.{n}", lineno, snippet)
                if raw[:1].isupper():
                    bucket["ccall:" + raw] += 1
            for m in _ATTR_RE.finditer(_QUOTED_RE.sub(" ", code)):
                if m.group(1).lower() not in _NOT_ATTRS:
                    hit("attr:" + m.group(1).lower(), lineno, snippet)
            for tok in _TOKEN_RE.findall(code):
                bucket["tok:" + tok.lower()] += 1
                if tok[:1].isupper():
                    hit("ctok:" + tok, lineno, snippet)

    def has_calls(self) -> bool:
        return any(not k.startswith(("tok:", "ctok:")) for k in self.counts)

    def has_doc_usage(self) -> bool:
        return any(not k.startswith(("tok:", "ctok:")) for k in self.doc)

    # ---- serialisation (research cache) ------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {"counts": dict(self.counts), "doc": dict(self.doc), "test": dict(self.test),
                "sites": {k: [list(s) for s in v] for k, v in self.sites.items() if v},
                "files": dict(self.files), "aliases": {k: dict(v) for k, v in self.aliases.items()}}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Usage":
        u = cls(counts=Counter(d.get("counts", {})), doc=Counter(d.get("doc", {})), test=Counter(d.get("test", {})),
                files=dict(d.get("files", {})))
        for k, v in d.get("sites", {}).items():
            u.sites[k] = [tuple(s) for s in v]
        for k, v in d.get("aliases", {}).items():
            u.aliases[k] = Counter(v)
        return u


def count_usage(text: str, counter: Counter) -> Counter:   # backwards-compatible helper
    Usage(counts=counter).add_text(text, keep_sites=False)
    return counter


class UsageMiner:
    """Docs/tutorials/examples and tests are excluded from extraction but are the evidence of real usage.

    Every matching file is considered; when there are too many, files are sampled *evenly* (never cut off
    alphabetically, which used to drop whole directories such as pandas' `doc/`). Release notes,
    changelogs and API reference listings are pruned: they mention every name, internals included, and
    say nothing about what learners use.
    """
    DOC_DIRS = {"doc", "docs", "documentation", "tutorial", "tutorials", "guide", "guides", "user_guide",
                "getting_started", "examples", "example", "samples", "sample", "demo", "demos", "notebooks",
                "cookbook", "howto"}
    TEST_DIRS = {"tests", "test", "_tests", "testing", "spec", "specs", "__tests__"}
    PRUNE = {".git", ".github", "node_modules", ".venv", "venv", "build", "_build", "dist", "site-packages",
             "third_party", "thirdparty", "vendor", "__pycache__", ".tox", "whatsnew", "changelog", "changes",
             "release", "releases", "release_notes", "news", "reference", "development"}
    DIRS = DOC_DIRS | TEST_DIRS   # backwards-compatible name
    EXTS = {"python": (".py", ".rst", ".md", ".ipynb"),
            "cpp": (".cpp", ".cc", ".cxx", ".c", ".h", ".hpp", ".md", ".rst"),
            "javascript": (".js", ".mjs", ".cjs", ".ts", ".md"), "java": (".java", ".md")}

    def __init__(self) -> None:
        self.symlinks_skipped: list[str] = []

    @staticmethod
    def _root_doc(name: str) -> bool:
        """README, UserGuide.md, Troubleshooting.md, TUTORIAL.rst ... at the top level; not changelogs etc."""
        if name.lower().startswith("readme"):
            return True
        return name.lower().endswith((".md", ".rst")) and not _ROOT_DOC_SKIP.search(name)

    @staticmethod
    def _sample(files: list[Path], k: int) -> list[Path]:
        if len(files) <= k:
            return files
        return [files[(i * len(files)) // k] for i in range(k)]

    def _walk(self, root: Path, exts: tuple[str, ...]) -> tuple[list[Path], list[Path]]:
        """(doc files, test files) under root. Symlinked files and directories are never entered."""
        docs: list[Path] = []
        tests: list[Path] = []
        if root.is_symlink():
            self.symlinks_skipped.append(root.name + "/")
            return docs, tests
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            here = Path(dirpath)
            keep = []
            for d in sorted(dirnames):
                if (here / d).is_symlink():
                    self.symlinks_skipped.append((here / d).relative_to(root).as_posix() + "/")
                elif d.lower() not in self.PRUNE:
                    keep.append(d)
            dirnames[:] = keep
            rel = {p.lower() for p in here.relative_to(root).parts}
            in_test, in_doc = bool(rel & self.TEST_DIRS), bool(rel & self.DOC_DIRS)
            for f in sorted(filenames):
                p = here / f
                if p.suffix.lower() not in exts:
                    continue
                if p.is_symlink():
                    self.symlinks_skipped.append(p.relative_to(root).as_posix())
                    continue
                if in_test:
                    tests.append(p)
                elif in_doc or (not rel and self._root_doc(f)):
                    docs.append(p)
        return docs, tests

    def mine(self, root: Path, language: str, max_files: Optional[int] = None, max_bytes: int = 400_000, *,
             max_doc_files: int = 1500, max_test_files: int = 1500) -> Usage:
        """Every docs/examples/tests file anywhere under root, plus top-level README and guides.
        max_files (the old single cap) caps docs and tests separately when given."""
        if max_files is not None:
            max_doc_files = max_test_files = max_files
        root = Path(root)
        docs, tests = self._walk(root, self.EXTS.get(language, ()))
        usage = Usage()
        n_doc = self._read(usage, self._sample(docs, max_doc_files), root, "doc", max_bytes)
        n_test = self._read(usage, self._sample(tests, max_test_files), root, "test", max_bytes)
        usage.files = {"doc_files_found": len(docs), "doc_files_read": n_doc,
                       "test_files_found": len(tests), "test_files_read": n_test}
        return usage

    def mine_paths(self, paths: Iterable[Path], root: Path, language: str, max_files: int = 1500,
                   max_bytes: int = 400_000, source: str = "test") -> Usage:
        """Only the given files/directories (CPython keeps a module's tests in Lib/test/test_<name>)."""
        exts = self.EXTS.get(language, ())
        files: list[Path] = []
        for p in paths:
            p = Path(p)
            if p.is_symlink():
                self.symlinks_skipped.append(p.name)
            elif p.is_dir():
                files += iter_files(p, exts, ignore_dirs=self.PRUNE, skipped=self.symlinks_skipped)
            elif p.is_file() and p.suffix in exts:
                files.append(p)
        usage = Usage()
        n = self._read(usage, self._sample(files, max_files), Path(root), source, max_bytes)
        usage.files = {f"{source}_files_found": len(files), f"{source}_files_read": n}
        return usage

    def mine_for(self, src: SourceSet) -> Usage:
        """Scope mining to the library's own docs/tests, never a shared parent directory."""
        root = Path(src.source_root or "")
        if not src.source_root or not root.is_dir():
            return Usage()
        if src.is_stdlib:   # CPython keeps a module's tests in Lib/test/test_<name>[.py|/]
            top = src.library.split(".")[0]
            return self.mine_paths(sorted((root / "test").glob(f"test_{top}*")), root, src.language)
        installed = src.provenance == "installed_distribution" or \
            bool({"site-packages", "dist-packages"} & set(root.parts))
        if installed and src.api_root and Path(src.api_root).resolve() != root.resolve():
            api = Path(src.api_root)   # site-packages: look only inside the package itself
            return self.mine(api, src.language) if api.is_dir() else Usage()
        return self.mine(root, src.language)

    @staticmethod
    def _read(usage: Usage, files: Iterable[Path], root: Path, source: str, max_bytes: int) -> int:
        n = 0
        for f in files:
            text = safe_read_text(f, root, limit=max_bytes)
            if not text:
                continue
            try:
                rel = f.relative_to(root).as_posix()
            except ValueError:
                continue
            usage.add_text(text, rel, source=source)
            n += 1
        return n
