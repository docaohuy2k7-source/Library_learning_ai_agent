"""Check a supplied document against the library's real source before anything in it is taught.

For every section of the document:
1. API mentions (`pd.read_csv`, `DataFrame.groupby(...)`, `fmt::format`, `Gson.toJson`) are resolved against the
   APIs extracted from the exact version. A name that looks like this library's API but does not exist in this
   version is a contradiction (typo, other version, or invented).
2. Calls in code are checked against signatures: unknown keyword arguments (Python), and too many / too few
   arguments where every overload disagrees.
3. Version statements ("New in version 3.0", "added in 2.1", "since 1.5", "deprecated in 2.0", "removed in 3.0")
   are compared with the studied version.
4. Use of deprecated APIs is a warning, not a contradiction.
5. Code examples in the studied language are run in the sandbox through the caller's `runner` (when given):
   an example that fails because of the library (missing attribute, wrong arguments, failed doctest) is a
   contradiction; one that only lacks context (undefined names, `...`) is skipped as incomplete.

A section is "verified" when it makes at least one checkable claim (an API it names, or an example that ran),
nothing contradicts the source and every call that may be this library's was checked; "partially_verified" when
some such calls could not be checked (listed in `unchecked`); "contradicted" when something contradicts the
source; otherwise "unverified" (prose with nothing to check, or no source to check against). Only verified
sections are `usable_for_lectures`.

`Name()` in prose names a function; only calls with arguments, or calls in code, are checked for arity. C++
member calls through pointers (`io.Fonts->AddFontFromFileTTF(...)`) are followed; when the receiver's type is
unknown but the method name belongs to exactly one API of the library, that API is assumed and said so.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from ..models import ApiRecord, DocExampleCheck, DocReport, DocSection
from ..util import iter_files, safe_read_text, short_name, versions_equal
from .readers import CodeBlock, Document

MAX_RUNS_PER_DOC = 30
MAX_TOKEN_BYTES = 80_000_000
SOURCE_SUFFIXES = {"python": (".py", ".pyi"), "javascript": (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".tsx"),
                   "java": (".java",), "cpp": (".h", ".hh", ".hpp", ".hxx", ".h++", ".ipp", ".inl", ".tpp",
                                               ".c", ".cc", ".cpp", ".cxx")}


@dataclass
class RunOutcome:
    ok: bool
    stdout: str = ""
    stderr: str = ""
    skipped: str = ""            # why it was not run (no sandbox ...)


Runner = Callable[[str, str], RunOutcome]       # (language, program) -> outcome

_CHAIN_RE = re.compile(r"(?<![\w$.:>])([A-Za-z_$][\w$]*(?:(?:\.|::|->)[A-Za-z_$][\w$]*)+)(\s*\()?")
_GENERIC = frozenset({"size", "data", "begin", "end", "empty", "clear", "get", "set", "reset", "swap", "push", "pop",
                      "add", "remove", "find", "insert", "erase", "append", "update", "close", "open", "read", "write",
                      "init", "load", "save", "run", "start", "stop", "free", "copy", "next", "value", "values",
                      "keys", "items", "length", "name", "type", "format", "print", "draw", "render", "toString"})
_CALL_RE = re.compile(r"(?<![\w$.:])([A-Za-z_$][\w$]*)\s*\(")
_INLINE_RE = re.compile(r"`([^`\n]{1,120})`")
_VCLAIM_RE = re.compile(r"(?i)\b(new in version|added in(?: version)?|available since|since version|since v?|"
                        r"deprecated (?:since|in)(?: version)?|removed in(?: version)?|changed in version)\s+"
                        r"v?(\d+(?:\.\d+){0,2})")
_DOCVER_RE = re.compile(r"(?i)\b(?:version|v|release)\s+(\d+\.\d+(?:\.\d+)?)\b")
_ALIAS_RE = re.compile(r"(?m)^\s*import\s+([\w.]+)\s+as\s+(\w+)|^\s*import\s+(\w+)\s*$|"
                       r"(?:const|let|var)\s+(\w+)\s*=\s*require\(\s*['\"]([\w@/.\-]+)['\"]|"
                       r"import\s+(?:\*\s+as\s+)?(\w+)\s+from\s+['\"]([\w@/.\-]+)['\"]")
_INCOMPLETE = {
    "python": re.compile(r"NameError: name '(\w+)' is not defined|SyntaxError|IndentationError"),
    "javascript": re.compile(r"ReferenceError: (\w+) is not defined|SyntaxError"),
    "cpp": re.compile(r"'(\w+)' was not declared in this scope|use of undeclared identifier '(\w+)'|"
                      r"expected .* before|does not name a type"),
    "java": re.compile(r"cannot find symbol\s+symbol:\s+variable (\w+)|class, interface, enum, or record expected|"
                       r"';' expected|illegal start of"),
}
_ENVIRONMENT = re.compile(r"ConnectionError|ProxyError|ConnectTimeout|ReadTimeout|URLError|gaierror|"
                          r"Name or service not known|ECONNREFUSED|ENOTFOUND|EAI_AGAIN|Network is unreachable|"
                          r"Temporary failure in name resolution|FileNotFoundError|No such file or directory|"
                          r"ENOENT|PermissionError|EACCES|java\.net\.\w+Exception|java\.io\.FileNotFoundException")
_MISSING_MODULE = re.compile(r"No module named '([\w.]+)'|Cannot find module '([^']+)'|"
                             r"fatal error: ([\w/.]+): No such file|package ([\w.]+) does not exist")


def source_tokens(root, language: str) -> set[str]:
    """Every identifier that appears in the library's source. A name the document attributes to the library
    that appears nowhere in its source is invented or from another version; one that appears but was not
    extracted as public API (module-level instances, inherited members) is only 'unconfirmed'."""
    tokens: set[str] = set()
    total = 0
    for path in iter_files(Path(root), SOURCE_SUFFIXES.get(language, ())):
        text = safe_read_text(path, Path(root), limit=5_000_000)
        total += len(text)
        tokens.update(re.findall(r"[A-Za-z_$][\w$]*", text))
        if total > MAX_TOKEN_BYTES:
            break
    return tokens


def _vkey(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


def _later(a: str, b: str) -> bool:
    """version a > version b (1.10 > 1.9; compared on the parts both give)."""
    ka, kb = _vkey(a), _vkey(b)
    n = min(len(ka), len(kb))
    return ka[:n] > kb[:n]


class DocVerifier:
    def __init__(self, records: list[ApiRecord], language: str, library: str, version: Optional[str],
                 import_names: Optional[list[str]] = None, runner: Optional[Runner] = None, run_examples: bool = True,
                 tokens: Optional[set[str]] = None):
        self.tokens = tokens
        self.language, self.library, self.version = language, library, version or ""
        self.runner = runner if run_examples else None
        self.records = [r for r in records if r.kind != "constructor"]
        self.by_q: dict[str, list[ApiRecord]] = defaultdict(list)
        self.by_scoped: dict[str, list[ApiRecord]] = defaultdict(list)
        self.by_short: dict[str, list[ApiRecord]] = defaultdict(list)
        self.classes: set[str] = set()
        self.modules: set[str] = set()
        for r in self.records:
            self.by_q[r.qualified_name].append(r)
            self.by_scoped[r.name].append(r)
            self.by_short[short_name(r.name)].append(r)
            if r.kind in ("class", "enum", "exception", "protocol", "interface", "struct"):
                self.classes.add(short_name(r.name))
            for part in re.split(r"\.|::|/", r.module or ""):
                if part:
                    self.modules.add(part)
        lib = library.split("/")[-1].removeprefix("node:")
        self.roots = {n for n in (import_names or []) if n} | {lib, lib.replace("-", "_"), lib.split(".")[0]}
        self.roots |= {r.module.split(".")[0].split("::")[0] for r in self.records if r.module}
        self.runs = 0

    @staticmethod
    def _key(r: ApiRecord) -> str:
        return r.api_id or r.qualified_name

    # ---- resolution ---------------------------------------------------------------------------
    def _aliases(self, text: str) -> dict[str, str]:
        out = {}
        for m in _ALIAS_RE.finditer(text):
            if m.group(1):
                out[m.group(2)] = m.group(1)
            elif m.group(3):
                out[m.group(3)] = m.group(3)
            elif m.group(4):
                out[m.group(4)] = m.group(5)
            elif m.group(6):
                out[m.group(6)] = m.group(7)
        return out

    def _types(self, text: str, aliases: dict[str, str]) -> dict[str, str]:
        """Variables whose class is evident: `s = requests.Session()`, `const e = new EventEmitter()`,
        `Gson gson = ...`, `fmt::memory_buffer buf;` -> {variable: class name}."""
        out: dict[str, str] = {}
        for m in re.finditer(r"(?:\b(?:const|let|var|auto|final)\s+)?\b(\w+)\s*=\s*(?:new\s+)?"
                             r"([A-Za-z_$][\w$.:]*)\s*[({<]", text):
            cls = re.split(r"\.|::", m.group(2))[-1]
            if cls in self.classes and (m.group(2) == cls or self.resolve(m.group(2), aliases, {})[0]):
                out[m.group(1)] = cls
        for m in re.finditer(r"(?m)(?:^|[;{(,]\s*)\s*(?:final\s+|const\s+)?([A-Za-z_][\w.:]*)(?:<[^;=()]*>)?"
                             r"[&*\s]+(\w+)\s*(?:=|;|\(|\{)",
                             text):
            cls = re.split(r"\.|::", m.group(1))[-1]
            if cls in self.classes and m.group(2) not in ("return", "new"):
                out[m.group(2)] = cls
        return out

    def resolve(self, chain: str, aliases: dict[str, str], types: Optional[dict[str, str]] = None
                ) -> tuple[list[ApiRecord], bool]:
        """(records the dotted name refers to, whether it claims to be this library's API)."""
        chain = chain.replace("->", ".")
        sep = "::" if "::" in chain else "."
        parts = chain.split(sep)
        head = parts[0]
        if types and head in types and head not in aliases and head not in self.roots:
            hits = []
            for s in ((".", "::") if self.language == "cpp" else (sep,)):   # C++ records are Class::member
                hits = hits or self.by_scoped.get(s.join([types[head]] + parts[1:]), [])
            return hits, False               # a typed variable only adds positive evidence (methods may be inherited)
        real = aliases.get(head, head).removeprefix("node:")
        ours = real.split(".")[0] in self.roots or head in self.classes or real in self.roots
        if not ours:
            return [], False
        tail = parts[1:] if (head in aliases or head in self.roots) else parts
        candidates = []
        full = sep.join([real] + parts[1:])
        if full in self.by_q:
            candidates = self.by_q[full]
        else:
            key = sep.join(tail)
            if tail and all(t in self.modules for t in tail):
                return [], False                 # a module path (`requests.auth`), not an API item
            candidates = self.by_scoped.get(key) or []
            if not candidates and len(tail) >= 2 and tail[0] in self.modules:     # submodule.Name
                candidates = self.by_scoped.get(sep.join(tail[1:])) or []
            if not candidates and len(tail) >= 2 and sep == "." and tail[0] not in self.classes:
                candidates = self.by_scoped.get(sep.join(tail[-2:])) or []      # sub.module.Class.method
        if not candidates and len(tail) >= 2 and tail[0] not in self.classes and head not in self.roots:
            return [], False                     # obj.method on a variable we cannot type: not a claim
        if not candidates and not tail:
            return [], False
        return candidates, True

    # ---- one document ----------------------------------------------------------------------------
    def verify(self, doc: Document, source_available: bool = True) -> DocReport:
        rep = DocReport(doc.path, doc.format, doc.title, problems=list(doc.problems))
        if not doc.sections:
            rep.status = "unreadable" if doc.problems else "unverified"
            return rep
        whole = doc.text + "\n" + "\n".join(c.code for s in doc.sections for c in s.code)
        aliases = self._aliases(whole)
        head = doc.title + "\n" + "\n".join(s.heading + "\n" + s.text for s in doc.sections[:2])[:3000]
        lib = re.escape(self.library.split("/")[-1].removeprefix("node:"))
        for rx in (_DOCVER_RE, re.compile(rf"(?i)\b{lib}\s+v?(\d+\.\d+(?:\.\d+)?)\b")):
            for m in rx.finditer(head):
                if m.group(1) not in rep.version_claims:
                    rep.version_claims.append(m.group(1))
        if self.version and rep.version_claims:
            stated = rep.version_claims[0]
            if not (versions_equal(stated, self.version) or self.version.startswith(stated + ".") or
                    stated.startswith(self.version + ".")):
                rep.problems.append(f"The document says it covers version {stated}; you study {self.version}. "
                                    "Each section is checked against the studied version.")
        for s in doc.sections:
            rep.sections.append(self._section(s, aliases, source_available))
        counts: dict[str, int] = defaultdict(int)
        for sec in rep.sections:
            counts[sec.status] += 1
            for ex in sec.examples:
                counts["examples_" + ex.status] += 1
        rep.summary = dict(counts)
        checked = [s for s in rep.sections if s.status != "unverified"]
        if counts["contradicted"]:
            rep.status = "contradicted"
        elif checked and counts["verified"] == len([s for s in rep.sections if s.text or s.examples]):
            rep.status = "verified"
        elif counts["verified"]:
            rep.status = "partially_verified"
        else:
            rep.status = "unverified"
        return rep

    def _section(self, s, aliases: dict[str, str], source_available: bool) -> DocSection:
        sec = DocSection(heading=s.heading, text=s.text[:3000])
        if not source_available:
            sec.problems.append("No source of the library was available to check this against.")
            return sec
        contra: list[str] = []
        warn: list[str] = []
        apis: dict[str, ApiRecord] = {}
        texts = [m.group(1) for m in _INLINE_RE.finditer(s.text)]
        ours_code = [c for c in s.code if self._same_language(c)]
        unchecked: list[str] = []
        sources = [(t, True) for t in texts] + [(c.code, False) for c in ours_code]
        for text, prose in sources:
            local = {**aliases, **self._aliases(text)}
            types = self._types(text, local)
            for m in _CHAIN_RE.finditer(text):
                chain = m.group(1).replace("->", ".") if "::" not in m.group(1) else m.group(1)
                hits, claim = self.resolve(m.group(1), local, types)
                assumed = False
                if not hits and not claim and m.group(2) and ("." in chain or "->" in m.group(1)):
                    hits, assumed = self._by_unique_name(chain, unchecked)
                if hits:
                    for r in hits[:1]:
                        apis[self._key(r)] = r
                        if assumed:
                            warn.append(f"`{m.group(1)}` taken as `{r.qualified_name}` (the only API of "
                                        f"{self.library} with this name).")
                    after = text[m.end() - 1:]
                    # `Begin()` in prose names the function; only a call with arguments states an arity
                    if m.group(2) and not (prose and re.match(r"\(\s*\)", after)):
                        problem = self._arity(m.group(1), after, hits)
                        if problem:
                            contra.append(problem)
                elif claim:
                    self._missing(chain, contra, warn)
            imported = set()                     # `from lib import name` / `import { name } from 'lib'`
            for fm in re.finditer(r"(?m)^\s*from\s+([\w.]+)\s+import\s+(?:\(([^)]*)\)|([\w \t,]+))", text):
                if fm.group(1).split(".")[0] in self.roots:
                    names = (fm.group(2) or fm.group(3) or "").replace("\n", " ")
                    imported |= {n.strip().split(" as ")[0].strip() for n in names.split(",") if n.strip()}
            for fm in re.finditer(r"import\s*\{([^}]*)\}\s*from\s*['\"]([\w@/.:\-]+)['\"]", text):
                if fm.group(2).removeprefix("node:").split("/")[0] in self.roots:
                    imported |= {n.strip().split(" as ")[0] for n in fm.group(1).split(",") if n.strip()}
            for name in imported:
                hits = self.by_short.get(name)
                if hits:
                    apis[self._key(hits[0])] = hits[0]
                elif name and name[0] != "*" and name not in self.modules:
                    self._missing(name, contra, warn)
        for r in apis.values():
            if r.deprecated:
                warn.append(f"`{r.name}` is deprecated in this version.")
        for m in _VCLAIM_RE.finditer(s.text):
            kind, ver = m.group(1).lower(), m.group(2)
            if not self.version:
                break
            if kind.startswith(("new in", "added", "available since", "since")) and _later(ver, self.version):
                contra.append(f"Says '{m.group(0)}', but you study {self.version}: that part is not in your version.")
            elif kind.startswith("removed") and not _later(ver, self.version):
                contra.append(f"Says '{m.group(0)}': already removed in {self.version}.")
            elif kind.startswith("deprecated") and not _later(ver, self.version):
                warn.append(f"Says '{m.group(0)}': deprecated in your version.")
        for i, block in enumerate(ours_code):
            check = self._run(i, block)
            if check is not None:
                sec.examples.append(check)
                if check.status == "failed":
                    contra.append(f"Example {i + 1} fails with {self.library} {self.version}: {check.detail}")
        sec.apis = list(apis)
        sec.unchecked = list(dict.fromkeys(unchecked))[:20]
        if sec.unchecked:
            warn.append(f"{len(sec.unchecked)} call(s) could not be checked (the object's type is unknown and "
                        f"several APIs have that name): {', '.join(sec.unchecked[:5])}"
                        + (" ..." if len(sec.unchecked) > 5 else ""))
        sec.problems = list(dict.fromkeys(contra + warn))[:12]
        passed = any(e.status == "passed" for e in sec.examples)
        if contra:
            sec.status = "contradicted"
        elif (apis or passed) and sec.unchecked:
            sec.status = "partially_verified"
        elif apis or passed:
            sec.status = "verified"
        else:
            sec.status = "unverified"
            if s.text.strip():
                sec.problems.append("No API statement or runnable example to check (background text).")
        sec.usable_for_lectures = sec.status == "verified"
        return sec

    def _by_unique_name(self, chain: str, unchecked: list[str]) -> tuple[list[ApiRecord], bool]:
        """`obj.Method(` on an object whose type is unknown: the library's API when exactly one method of the
        library has that (non-generic) name; a name shared by several of its APIs is recorded as unchecked."""
        last = re.split(r"\.|::", chain)[-1]
        if last in _GENERIC or len(last) < 5:
            return [], False
        cands = [r for r in self.by_short.get(last, []) if r.parent and r.kind == "method"]
        if len({r.qualified_name for r in cands}) == 1:
            return cands, True
        if cands:
            unchecked.append(chain)
        return [], False

    def _missing(self, chain: str, contra: list[str], warn: list[str]) -> None:
        parts = [p for p in re.split(r"\.|::", chain) if p]
        names = [p for p in parts if p not in self.roots]
        where = f"{self.library} {self.version}".strip()
        if self.tokens is not None:
            absent = [p for p in names if p not in self.tokens]
            if absent:
                contra.append(f"`{chain}`: `{absent[-1]}` does not appear anywhere in the source of {where}"
                              + self._suggest(absent[-1]))
            else:
                warn.append(f"`{chain}` is not among the public APIs found in {where} (it exists in the source; "
                            "it may be internal, inherited or created at run time): check before teaching it.")
            return
        hint = self._suggest(names[-1] if names else chain)
        if hint:
            contra.append(f"`{chain}` is not an API of {where}{hint}")
        else:
            warn.append(f"`{chain}` was not found among the public APIs of {where}.")

    def _same_language(self, c: CodeBlock) -> bool:
        lang = {"typescript": "javascript"}.get(c.language, c.language)
        return lang == self.language or (not c.language and bool(c.code.strip()))

    def _suggest(self, chain: str) -> str:
        import difflib
        last = re.split(r"\.|::", chain)[-1]
        close = difflib.get_close_matches(last, list(self.by_short), n=2, cutoff=0.75)
        return f" (did you mean {', '.join(close)}?)" if close else ""

    # ---- signatures -----------------------------------------------------------------------------
    @staticmethod
    def _args(after: str) -> Optional[list[str]]:
        """Top-level arguments of the call that starts at after[0] == '('."""
        depth, cur, out = 0, "", []
        for i, ch in enumerate(after):
            if ch in "([{":
                depth += 1
                if depth == 1 and ch == "(":
                    continue
            elif ch in ")]}":
                depth -= 1
                if depth == 0:
                    if cur.strip():
                        out.append(cur.strip())
                    return out
            if ch == "," and depth == 1:
                out.append(cur.strip())
                cur = ""
                continue
            if depth >= 1:
                cur += ch
            if i > 2000:
                break
        return None

    def _arity(self, chain: str, after: str, hits: list[ApiRecord]) -> str:
        args = self._args(after)
        if args is None or any(a.startswith(("*", "...")) or a == "..." for a in args):
            return ""
        positional = [a for a in args if not (self.language == "python" and re.match(r"^\w+\s*=[^=]", a))]
        keywords = [a.split("=", 1)[0].strip() for a in args
                    if self.language == "python" and re.match(r"^\w+\s*=[^=]", a)]
        verdicts = []
        for r in hits:
            if r.kind not in ("function", "method", "class"):
                return ""
            params = [p for p in r.parameters if p.strip() and p.strip() not in ("self", "cls", "/", "*")]
            names = [re.split(r"[:=]", p.lstrip("*&"))[0].strip().split()[-1] if p.strip() else "" for p in params]
            variadic = any(p.lstrip().startswith(("*", "...")) or p.rstrip().endswith("...") or "..." in p
                           for p in params)
            kwvar = any(p.lstrip().startswith("**") for p in params)
            optional = [("=" in p) or p.split(":")[0].rstrip().endswith("?") or "?:" in p for p in params]
            required = sum(1 for p, o in zip(params, optional) if not o and not p.lstrip().startswith("*"))
            if not params and r.kind == "class" and not r.constructors:
                return ""                        # constructor unknown: do not judge
            bad = []
            if not variadic and len(positional) > len(params):
                bad.append(f"{len(positional)} positional argument(s), takes at most {len(params)}")
            if len(positional) + len(keywords) < required and not variadic and not kwvar:
                bad.append(f"needs at least {required} argument(s)")
            unknown = [k for k in keywords if k not in names and not kwvar]
            if unknown:
                bad.append(f"no parameter named {', '.join(unknown)}")
            verdicts.append(bad)
        if verdicts and all(verdicts):            # every overload disagrees
            return f"`{chain}(...)` does not match the signature in this version: {verdicts[0][0]}."
        return ""

    # ---- examples --------------------------------------------------------------------------------
    def _program(self, block: CodeBlock) -> tuple[str, str]:
        """(program text, how it was prepared)."""
        code = block.code
        if self.language == "python" and block.doctest:
            body = code.replace('"""', '\\"\\"\\"')
            return ("import doctest\n"
                    f'_SRC = """{body}\n"""\n'
                    "_t = doctest.DocTestParser().get_doctest(_SRC, {}, 'doc', 'doc', 0)\n"
                    "_r = doctest.DocTestRunner(optionflags=doctest.ELLIPSIS | doctest.NORMALIZE_WHITESPACE)\n"
                    "_r.run(_t, out=lambda s: print(s, end=''))\n"
                    "print('__DOCTEST__', _r.failures, _r.tries)\n"), "doctest"
        if self.language == "java" and not re.search(r"\bclass\s+\w+", code):
            imports = "\n".join(l for l in code.splitlines() if l.strip().startswith("import "))
            body = "\n".join(l for l in code.splitlines() if not l.strip().startswith("import "))
            return (f"{imports}\npublic class Main {{\n  public static void main(String[] args) throws Exception {{\n"
                    f"{body}\n  }}\n}}\n"), "wrapped in Main.main"
        if self.language == "cpp" and not re.search(r"\bint\s+main\s*\(", code):
            incs = "\n".join(l for l in code.splitlines() if l.strip().startswith("#include"))
            body = "\n".join(l for l in code.splitlines() if not l.strip().startswith("#include"))
            return f"{incs}\n#include <iostream>\nint main() {{\n{body}\nreturn 0;\n}}\n", "wrapped in main()"
        return code, "as written"

    def _run(self, i: int, block: CodeBlock) -> Optional[DocExampleCheck]:
        if block.language in ("shell", "text", "json", "xml", "yaml", "toml"):
            return None
        code = block.code.strip()
        if not code:
            return None
        if self.runner is None:
            return DocExampleCheck(i, block.language or self.language, "skipped", "no sandbox runner given",
                                   code[:2000])
        placeholder = re.search(r"<[a-z_ ]+>|\.\.\.\s*$|#\s*\.\.\.|//\s*\.\.\.|\byour[_ ]\w+", code)
        if placeholder and not block.doctest:
            return DocExampleCheck(i, self.language, "skipped", "incomplete snippet (placeholders)", code[:2000])
        if self.runs >= MAX_RUNS_PER_DOC:
            return DocExampleCheck(i, self.language, "skipped", "run limit for this document reached", code[:2000])
        self.runs += 1
        program, how = self._program(block)
        out = self.runner(self.language, program)
        if out.skipped:
            return DocExampleCheck(i, self.language, "skipped", out.skipped, code[:2000])
        err_lines = [l for l in (out.stderr or "").strip().splitlines() if l.strip()]
        last = next((l.strip() for l in reversed(err_lines) if re.match(r"^\s*[\w.]+(Error|Exception|Warning)\b|"
                                                                        r"^\s*error[: ]|^.*: error:", l)),
                    err_lines[-1].strip() if err_lines else "")
        if last in err_lines or any(l.strip() == last for l in err_lines):      # javac: the symbol it misses
            at = next(i for i, l in enumerate(err_lines) if l.strip() == last)
            extra = [l.strip() for l in err_lines[at + 1:at + 6]
                     if re.match(r"^\s*(symbol|location|required|found|reason)\s*:", l)]
            if extra:
                last = f"{last} ({'; '.join(extra)})"
        if _ENVIRONMENT.search(out.stderr or ""):
            return DocExampleCheck(i, self.language, "skipped",
                                   f"needs network or files the sandbox does not have ({last[:160]})", code[:2000])
        if how == "doctest":
            m = re.search(r"__DOCTEST__ (\d+) (\d+)", out.stdout)
            if m and out.ok and m.group(1) == "0":
                return DocExampleCheck(i, self.language, "passed", f"doctest: {m.group(2)} example(s) passed",
                                       code[:2000])
            if m:
                return DocExampleCheck(i, self.language, "failed",
                                       f"doctest: {m.group(1)} of {m.group(2)} example(s) failed: "
                                       + out.stdout[:400].strip(), code[:2000])
        if out.ok:
            return DocExampleCheck(i, self.language, "passed", f"ran ({how})", code[:2000])
        mm = _MISSING_MODULE.search(out.stderr or "")
        if mm:
            missing = next(g for g in mm.groups() if g)
            if missing.split(".")[0].split("/")[0] not in self.roots and not missing.startswith(tuple(self.roots)):
                return DocExampleCheck(i, self.language, "skipped", f"needs another package: {missing}", code[:2000])
        inc = _INCOMPLETE.get(self.language)
        m = inc.search(out.stderr or "") if inc else None
        if m:
            name = next((g for g in m.groups() if g), "")
            if not name or (name not in self.roots and name not in self.classes):
                needs = f": {name}" if name else ""
                return DocExampleCheck(i, self.language, "skipped",
                                       f"incomplete snippet (needs context it does not define{needs})", code[:2000])
        return DocExampleCheck(i, self.language, "failed", last[:500] or "the program failed", code[:2000])


def runner_from_sandbox(sandbox, env) -> Runner:
    """Adapt the app's Sandbox (sandbox.runner.Sandbox + a prepared Environment) to the Runner protocol."""
    def run(language: str, program: str) -> RunOutcome:
        if language != env.language:
            return RunOutcome(False, skipped=f"the sandbox is prepared for {env.language}, not {language}")
        res = sandbox.run(env, program)
        if res.timed_out:
            return RunOutcome(False, res.stdout, res.stderr,
                              skipped="timed out (a server, a prompt for input or a long job)")
        return RunOutcome(res.exit_code == 0, res.stdout, res.stderr)
    return run
