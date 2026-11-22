"""Mine real usage (calls, attribute access, identifiers) from a library's docs, examples and tests.

Two kinds of source, kept apart because they mean different things:
* doc  = README, docs/, tutorials, examples, notebooks: what users are *taught* to write.
* test = the library's own test suite: what maintainers exercise. Tests over-represent internals and test
         helpers, so the ranker gives them a smaller share of the usage signal.
Every key is counted at most PER_FILE_CAP times per file in `doc`/`test`, so one long page or one
exhaustive test file cannot decide what matters. Raw totals are kept in `counts`.

Copies are discounted (the UP-Miner / Context7 idea of not letting redundant examples dominate a ranking): a
docs line already seen, character for character, in k other docs files counts 1/(k+1). imgui ships the same
demo block in 30 example programs; those lines count about 4 times, not 30.

`programs` (SpotWeb's idea: what most client programs use is where to start) counts, per key, the example
programs (code files in the docs/examples folders) that use it at all, out of `files["programs"]`. A call in
every example program (imgui's CreateContext) is something every program needs, however few times the
prose mentions it.

`sequences` keeps, per example program and per Markdown code block, the library names in the order they are
first used. The ranker mines "A is used before B" from them (partial-order mining, Acharya et al. 2007;
Çergani et al. 2018) to order what is taught.

All file access goes through `safe_read_text` and a walk that never follows symlinks.
"""
from __future__ import annotations

import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from ..models import SourceSet
from ..util import iter_files, safe_read_text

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

    "name"            any call `name(` (lower-cased: kept for old callers)
    "mcall:name"      method call `x.name(` / `x->name(`              } the called name keeps its case:
    "fcall:name"      bare call `name(` (after `from pandas import read_csv`)   } `requests.Request(` is
    "qcall:recv.name" call on a receiver: `pd.read_csv(`, `fmt::format(`        } not `requests.request(`
                      (the receiver is lower-cased, because import aliases are matched lower-cased)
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
    sequences: list = field(default_factory=list)          # [{"program": bool, "names": [...]}] first-use order
    duplicate_lines: int = 0                               # docs lines that are copies of lines in other files
    programs: Counter = field(default_factory=Counter)     # key -> example programs using it (presence)
    _line_files: Counter = field(default_factory=Counter, repr=False)   # mining only: line -> docs files with it

    PER_FILE_CAP = 3
    MAX_SITES = 3
    MAX_SEQUENCES = 1500
    MAX_SEQUENCE_NAMES = 150
    _SEQ_CODE = (".py", ".js", ".mjs", ".cjs", ".ts", ".java", ".kt", ".c", ".cc", ".cpp", ".cxx", ".m", ".mm",
                 ".go", ".rs", ".swift", ".cs")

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
        if source == "doc":
            self._sequences(text, path)
            if path and "#" not in path and Path(path).suffix.lower() in self._SEQ_CODE:
                self.programs.update(k for k in local if not k.startswith("tok:"))
                self.files["programs"] = self.files.get("programs", 0) + 1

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
            bucket[key] += weight
            if path and weight == 1.0:
                self._site(key, path, lineno, snippet, source)

        lines = text.splitlines()
        norm = [" ".join(x.split()) for x in lines]
        weight = 1.0
        for lineno, line in enumerate(lines, 1):
            if source == "doc":                    # the k-th docs file with this exact line counts 1/k
                seen = self._line_files.get(norm[lineno - 1], 0) if norm[lineno - 1] else 0
                weight = 1.0 / (seen + 1)
                if seen and _CALL_RE.search(line):
                    self.duplicate_lines += 1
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
                    hit("mcall:" + raw, lineno, snippet)
                elif not before.endswith("::"):
                    hit("fcall:" + raw, lineno, snippet)
                if recv:
                    hit(f"qcall:{recv.group(1).lower()}.{raw}", lineno, snippet)
                if raw[:1].isupper():
                    bucket["ccall:" + raw] += weight
            for m in _ATTR_RE.finditer(_QUOTED_RE.sub(" ", code)):
                if m.group(1).lower() not in _NOT_ATTRS:
                    hit("attr:" + m.group(1).lower(), lineno, snippet)
            for tok in _TOKEN_RE.findall(code):
                bucket["tok:" + tok.lower()] += weight
                if tok[:1].isupper():
                    hit("ctok:" + tok, lineno, snippet)
        if source == "doc":
            self._line_files.update({x for x in norm if x})

    def _sequences(self, text: str, path: str) -> None:
        """First-use order of called names and capitalised type names: one list per example program, one per
        fenced code block of a Markdown/reST page. Order inside prose means nothing and is not recorded."""
        if len(self.sequences) >= self.MAX_SEQUENCES:
            return
        suffix = Path(path).suffix.lower() if path else ""
        if suffix in self._SEQ_CODE:
            blocks = [text]
        elif suffix in (".md", ".markdown", ".mdx", ".rst", ".txt", ".ipynb", ""):
            blocks, cur, inside = [], [], False
            for line in text.splitlines():
                if re.match(r"\s*(```|~~~)", line):
                    if inside and cur:
                        blocks.append("\n".join(cur))
                    cur, inside = [], not inside
                elif inside:
                    cur.append(line)
        else:
            return
        for block in blocks:
            seen: dict[str, None] = {}
            for m in re.finditer(r"[A-Za-z_$][\w$]*", _URL_RE.sub(" ", block)):
                name = m.group(0)
                if name in seen or name.lower() in _KEYWORDS:
                    continue
                rest = block[m.end():m.end() + 40]
                if name[:1].isupper() or re.match(r"\s*(?:<[^<>;(){}]*>)?\s*\(", rest):
                    seen[name] = None
                    if len(seen) >= self.MAX_SEQUENCE_NAMES:
                        break
            if len(seen) >= 2:
                self.sequences.append({"program": len(blocks) == 1 and suffix in self._SEQ_CODE,
                                       "names": list(seen)})
                if len(self.sequences) >= self.MAX_SEQUENCES:
                    return

    def has_calls(self) -> bool:
        return any(not k.startswith(("tok:", "ctok:")) for k in self.counts)

    def has_doc_usage(self) -> bool:
        return any(not k.startswith(("tok:", "ctok:")) for k in self.doc)

    # ---- serialisation (research cache) ------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {"counts": dict(self.counts), "doc": dict(self.doc), "test": dict(self.test),
                "sites": {k: [list(s) for s in v] for k, v in self.sites.items() if v},
                "files": dict(self.files), "aliases": {k: dict(v) for k, v in self.aliases.items()},
                "sequences": self.sequences, "duplicate_lines": self.duplicate_lines,
                "programs": dict(self.programs)}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Usage":
        u = cls(counts=Counter(d.get("counts", {})), doc=Counter(d.get("doc", {})), test=Counter(d.get("test", {})),
                files=dict(d.get("files", {})),
                sequences=[x if isinstance(x, dict) else {"program": False, "names": list(x)}
                           for x in d.get("sequences", [])],
                duplicate_lines=int(d.get("duplicate_lines", 0)), programs=Counter(d.get("programs", {})))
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
        usage.files.update({"doc_files_found": len(docs), "doc_files_read": n_doc,
                            "test_files_found": len(tests), "test_files_read": n_test,
                            "doc_lines_duplicate": usage.duplicate_lines})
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
        usage.files.update({f"{source}_files_found": len(files), f"{source}_files_read": n})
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
            usage.add_text(strip_comments(text, f.suffix.lower()), rel, source=source)
            n += 1
        return n


_C_LIKE = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".ipp", ".inl", ".java", ".kt", ".js", ".mjs",
           ".cjs", ".ts", ".tsx", ".mts", ".cts", ".jsx", ".cs", ".go", ".rs", ".swift", ".m", ".mm"}
_FENCE = re.compile(r"^\s*(```|~~~)")


def _strip_c(text: str) -> str:
    """// and /* */ comments blanked (newlines kept, so line numbers stay right); strings are left alone."""
    out, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch in "\"'`":
            j = i + 1
            while j < n and text[j] != ch and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i))
            i = j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(re.sub(r"[^\n]", " ", text[i:j]))
            i = j
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _strip_py(text: str) -> str:
    """# comments blanked (docstrings stay: their >>> examples are real usage)."""
    return "\n".join(re.sub(r"""^((?:[^#'"]|'[^'\n]*'|"[^"\n]*")*)#.*$""", r"\1", line) for line in text.split("\n"))


def strip_comments(text: str, suffix: str) -> str:
    """Commented-out code is not usage: `//ImGui::StyleColorsLight();` in 28 example programs counts 0 times.
    Source files lose their comments; Markdown/reST keep their prose but lose comments inside code blocks."""
    if suffix in _C_LIKE:
        return _strip_c(text)
    if suffix in (".py", ".pyi"):
        return _strip_py(text)
    if suffix in (".md", ".markdown", ".mdx", ".rst", ".txt", ".ipynb"):
        lines, inside = text.split("\n"), False
        for k, line in enumerate(lines):
            if _FENCE.match(line):
                inside = not inside
            elif inside:
                lines[k] = re.sub(r"""^((?:[^"'/]|"[^"\n]*"|'[^'\n]*'|/(?!/))*)//.*$""", r"\1", line)
        return "\n".join(lines)
    return text
