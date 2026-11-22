"""TypeScript declarations (.d.ts, and .ts sources) -> ApiRecords, without a TypeScript parser.

Used for Node.js built-in modules (from @types/node) and for libraries written in TypeScript. A small scanner
skips strings, comments and template literals, matches braces, and reads declarations at module level:

    declare module "fs" { ... }            a module (also `declare module 'node:fs'`); its body is the API
    export namespace promises { ... }      a nested scope: fs.promises.readFile
    export function readFileSync(...): R;  functions (overloads are one API)
    export class ReadStream extends X {}   classes; members: methods, properties, constructor, static members
    export interface Stats { ... }         interfaces with methods are taught like classes; option bags are
                                           type aliases (low priority)
    export const constants: {...};         constants (a `const x: (a) => b` is a function)
    export type X = ...; export enum E {}  type aliases / enums

The JSDoc comment above a declaration becomes its description, doc and examples (@example blocks).
Bodies of implementations in .ts files are skipped. Private (`private`, `#x`, `_x`) members are not public.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional

from ..models import ApiRecord, SourceSet
from ..util import iter_files, safe_read_text
from .base import FunctionExtractor
from .doccomments import clean_comment

_IDENT = r"[A-Za-z_$][\w$]*"
_DECL_RE = re.compile(
    rf"^(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?"
    rf"(function\*?|class|interface|namespace|module|const|let|var|type|enum)\s+({_IDENT}|\"[^\"]+\"|'[^']+')")
_MEMBER_RE = re.compile(
    rf"^(?:(?:public|protected|private|static|readonly|abstract|declare|override|async|get|set)\s+)*"
    rf"({_IDENT}|\[Symbol\.\w+\]|constructor|new)\s*(\?)?\s*(<[^(]*?>)?\s*(\(|:)")


class _Scanner:
    """Splits a TypeScript source into top-level statements with their leading JSDoc and line numbers."""
    _TYPE_CONTEXT = ("=", ":", "|", "&", ",", "<", "(", "=>", "?", "[")

    def __init__(self, text: str):
        self.t = text
        self.n = len(text)

    def skip_string(self, i: int) -> int:
        q = self.t[i]
        i += 1
        while i < self.n:
            c = self.t[i]
            if c == "\\":
                i += 2
                continue
            if c == q:
                return i + 1
            if q == "`" and c == "$" and i + 1 < self.n and self.t[i + 1] == "{":
                i = self.match(i + 1, "{", "}")
                continue
            i += 1
        return i

    def skip_comment(self, i: int) -> int:
        if self.t.startswith("//", i):
            j = self.t.find("\n", i)
            return self.n if j < 0 else j
        j = self.t.find("*/", i + 2)
        return self.n if j < 0 else j + 2

    def match(self, i: int, open_c: str, close_c: str) -> int:
        """Index just after the bracket that closes the one at i."""
        depth = 0
        while i < self.n:
            c = self.t[i]
            if c in "\"'`":
                i = self.skip_string(i)
                continue
            if c == "/" and i + 1 < self.n and self.t[i + 1] in "/*":
                i = self.skip_comment(i)
                continue
            if c == open_c:
                depth += 1
            elif c == close_c:
                depth -= 1
                if depth == 0:
                    return i + 1
            i += 1
        return self.n

    def statements(self, start: int = 0, end: Optional[int] = None) -> list[tuple[str, str, int, int, int]]:
        """(statement head text, jsdoc, start, end, body_start) for each statement in [start, end).
        body_start >= 0 when the statement has a { body } (class/interface/namespace/module/function)."""
        end = self.n if end is None else end
        out = []
        i = start
        doc = ""
        while i < end:
            c = self.t[i]
            if c.isspace() or c == ";":
                i += 1
                continue
            if self.t.startswith("/**", i):
                j = self.skip_comment(i)
                doc = self.t[i:j]
                i = j
                continue
            if c == "/" and i + 1 < self.n and self.t[i + 1] in "/*":
                i = self.skip_comment(i)
                continue
            s = i
            body = -1
            while i < end:
                c = self.t[i]
                if c in "\"'`":
                    i = self.skip_string(i)
                    continue
                if c == "/" and i + 1 < self.n and self.t[i + 1] in "/*":
                    i = self.skip_comment(i)
                    continue
                if c in "([":
                    i = self.match(i, c, ")" if c == "(" else "]")
                    continue
                if c == "{":
                    head = self.t[s:i].rstrip()
                    if head.endswith(self._TYPE_CONTEXT) or re.search(r"\b(return|extends|keyof|typeof|in|of|import|export|type|default)$", head):
                        i = self.match(i, "{", "}")          # an object type / literal inside the statement
                        continue
                    body = i
                    i = self.match(i, "{", "}")
                    break
                if c == ";" or (c == "\n" and self._ends_statement(s, i)):
                    break
                i += 1
            out.append((self.t[s:body if body >= 0 else i].strip(), doc, s, i, body))
            doc = ""
        return out

    def _ends_statement(self, s: int, i: int) -> bool:
        head = self.t[s:i].rstrip()
        return bool(head) and not head.endswith((",", "(", "=", ":", "|", "&", "=>", "<", "extends", "?")) and \
            not self.t[i:].lstrip().startswith((".", "|", "&", "=>", "?", ":", "extends", ","))

    def line(self, pos: int) -> int:
        return self.t.count("\n", 0, pos) + 1


def _params(sig: str) -> list[str]:
    """Top-level comma split of the text between the first ( and its partner."""
    i = sig.find("(")
    if i < 0:
        return []
    depth, cur, out = 0, "", []
    for c in sig[i + 1:]:
        if c in "([{<":
            depth += 1
        elif c in ")]}>":
            if depth == 0 and c == ")":
                break
            depth -= 1
        if c == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
            continue
        cur += c
    if cur.strip():
        out.append(cur.strip())
    return [p for p in out if p and not p.startswith("this:")]


def _return_type(sig: str) -> str:
    i = sig.find("(")
    if i < 0:
        return ""
    depth = 0
    for j in range(i, len(sig)):
        if sig[j] == "(":
            depth += 1
        elif sig[j] == ")":
            depth -= 1
            if depth == 0:
                rest = sig[j + 1:].strip()
                return rest[1:].strip().rstrip(";") if rest.startswith(":") else ""
    return ""


def _squash(s: str, limit: int = 300) -> str:
    return re.sub(r"\s+", " ", s).strip()[:limit]


DOC_LIMIT = 6000          # Node's typings carry whole documentation pages, examples at the end


class TypeScriptExtractor(FunctionExtractor):
    language = "javascript"           # records are JavaScript APIs: Node runs the compiled JavaScript
    SUFFIXES = (".d.ts", ".ts", ".mts", ".cts")

    def __init__(self, modules: Optional[set[str]] = None):
        """modules: only these ambient module names (e.g. {"fs", "fs/promises"}); None = every file's API."""
        super().__init__()
        self.modules = modules

    def get_functions(self, doc_set: SourceSet) -> list[ApiRecord]:
        root = Path(doc_set.api_root or doc_set.source_root or ".")
        records: list[ApiRecord] = []
        files = [p for p in iter_files(root, (".ts", ".mts", ".cts"), skipped=self.coverage["symlinks_skipped"])
                 if not p.name.endswith((".test.ts", ".spec.ts"))]
        has_dts = any(p.name.endswith(".d.ts") for p in files)
        self.index: dict[str, list[tuple[str, _Scanner, list, str]]] = {}
        self.aliases: dict[tuple[str, str], str] = {}
        texts: dict[Path, str] = {}
        for p in files:                       # pass 1: every interface/class body, for inherited members
            if has_dts and self.modules is None and not p.name.endswith(".d.ts"):
                continue
            texts[p] = safe_read_text(p, root)
            if texts[p]:
                sc = _Scanner(texts[p])
                sc.rel = self.rel(doc_set, p)           # inherited members point at the base's own file
                try:
                    self._index(sc, sc.statements(), "")
                except (RecursionError, IndexError):
                    pass
        for p in files:
            if has_dts and self.modules is None and not p.name.endswith(".d.ts"):
                continue                      # declarations describe the public API; sources repeat it
            self.coverage["files_found"] += 1
            text = texts.get(p) or safe_read_text(p, root)
            if not text:
                self.coverage["files_skipped_too_large"].append(p.name)
                continue
            self.coverage["files_parsed"] += 1
            try:
                self._file(doc_set, p, text, records)
            except (RecursionError, IndexError) as exc:        # never fail the whole research for one file
                self.coverage["files_failed"].append(f"{p.name}: {exc}")
        seen, out = set(), []
        for r in records:                     # overloads: one API, the first declaration keeps its doc
            key = (r.module, r.name, r.kind)
            if key in seen:
                continue
            seen.add(key)
            out.append(r)
        return out

    # ---- one file -----------------------------------------------------------------------------
    def _file(self, ds: SourceSet, path: Path, text: str, out: list[ApiRecord]) -> None:
        sc = _Scanner(text)
        rel = self.rel(ds, path)
        default_module = ds.library if self.modules is None else ""
        for head, doc, s, e, body in sc.statements():
            m = _DECL_RE.match(re.sub(r"^\s*(?:@\w+(?:\([^)]*\))?\s*)+", "", head))
            if not m:
                continue
            kind, name = m.group(1), m.group(2).strip("\"'")
            if kind == "module" or (kind == "namespace" and name.startswith(("\"", "'"))):
                mod = name.removeprefix("node:")
                if body >= 0 and (self.modules is None or mod in self.modules):
                    # in an ambient module everything is exported, unless it says `export {}`
                    exported_all = not re.search(r"(?m)^\s*export\s*\{\s*\}", text[body:e])
                    self._scope(ds, sc, rel, body + 1, e - 1, mod, "", out, exported_all)
                continue
            if self.modules is not None:
                continue                      # with a module filter only `declare module` bodies count
            self._decl(ds, sc, rel, head, doc, s, e, body, default_module, "", out, head.startswith("export"))

    def _scope(self, ds, sc: _Scanner, rel: str, start: int, end: int, module: str, prefix: str,
               out: list[ApiRecord], exported_all: bool) -> None:
        stmts = sc.statements(start, end)
        # `export = path` (CommonJS-style module): the named declaration is the module's API. A const typed by
        # an interface (`const path: path.PlatformPath`) exposes that interface's members as module functions;
        # a namespace or class with that name is exported as is.
        target = next((m.group(1) for head, *_ in stmts
                       for m in [re.match(rf"^export\s*=\s*({_IDENT})", head)] if m), None)
        for head, doc, s, e, body in stmts:
            m = _DECL_RE.match(head)
            name = m.group(2) if m else ""
            exported = exported_all or head.startswith("export") or (target is not None and name == target)
            if target and name == target and m and m.group(1) == "namespace" and body >= 0:
                self._scope(ds, sc, rel, body + 1, e - 1, module, prefix, out, True)      # merged into the module
                continue
            if target and name == target and m and m.group(1) in ("const", "let", "var") and ":" in head:
                iface = head.split(":", 1)[1].strip().rstrip(";").split(".")[-1].split("<")[0].strip()
                members = self._find_body(sc, stmts, iface)
                if members is not None:
                    self._members(ds, sc, rel, members, module, prefix, out)
                    continue
            self._decl(ds, sc, rel, head, doc, s, e, body, module, prefix, out, exported)

    def _find_body(self, sc: _Scanner, stmts: list, name: str) -> Optional[list]:
        """Members of the interface/class `name`, searched in these statements and nested namespaces."""
        for head, doc, s, e, body in stmts:
            m = _DECL_RE.match(head)
            if not m or body < 0:
                continue
            if m.group(1) in ("interface", "class") and m.group(2) == name:
                return sc.statements(body + 1, e - 1)
            if m.group(1) == "namespace":
                found = self._find_body(sc, sc.statements(body + 1, e - 1), name)
                if found is not None:
                    return found
        return None

    def _decl(self, ds, sc: _Scanner, rel: str, head: str, doc: str, s: int, e: int, body: int, module: str,
              prefix: str, out: list[ApiRecord], exported: bool) -> None:
        m = _DECL_RE.match(head)
        if not m or not exported:
            return
        kind, name = m.group(1), m.group(2).strip("\"'")
        if name.startswith("_"):
            return
        scoped = f"{prefix}.{name}" if prefix else name
        line = sc.line(s)
        cmt = clean_comment(doc) if doc else ""
        if kind == "namespace" and body >= 0:
            self._scope(ds, sc, rel, body + 1, e - 1, module, scoped, out, True)
            return
        if kind.startswith("function"):
            self._add(ds, out, module, scoped, "function", head, cmt, rel, line, parent=prefix)
        elif kind == "class" or (kind == "interface" and body >= 0):
            members = sc.statements(body + 1, e - 1) if body >= 0 else []
            methods = [h for h, *_ in members if re.search(r"^[^:=]*\(", h)]
            k = "class" if kind == "class" or methods else "type_alias"
            ctor = next((h for h, *_ in members if re.match(r"^(constructor|new)\s*\(", h)), "")
            rec = self._add(ds, out, module, scoped, k, head, cmt, rel, line, parent=prefix,
                            params=_params(ctor) if ctor else [])
            if ctor:
                rec.constructors = [_squash(ctor)]
            if k == "class":
                have = self._members(ds, sc, rel, members, module, scoped, out)
                self._inherit(ds, rel, head, name, module, scoped, out, have, depth=0)
        elif kind == "enum":
            self._add(ds, out, module, scoped, "enum", head, cmt, rel, line, parent=prefix)
        elif kind == "type":
            self._add(ds, out, module, scoped, "type_alias", head, cmt, rel, line, parent=prefix)
        else:                                  # const / let / var
            typ = head.split(":", 1)[1] if ":" in head.split("=")[0] else ""
            is_fn = bool(re.search(r"^\s*(?:<[^>]*>\s*)?\([^)]*\)\s*=>", typ)) or "=>" in head.split("=", 1)[-1][:40]
            self._add(ds, out, module, scoped, "function" if is_fn else "constant", head, cmt, rel, line,
                      parent=prefix, params=_params(typ) if is_fn else [])

    # ---- inheritance (EventEmitter.on lives in NodeJS.EventEmitter, Server.listen in net.Server) ------------
    def _index(self, sc: _Scanner, stmts: list, ns: str) -> None:
        for head, doc, s, e, body in stmts:
            imp = re.match(r"^import\s*\{([^}]*)\}\s*from\s*[\"']([^\"']+)", head)
            if imp:                           # import { Server as NetServer } from "node:net"
                mod = imp.group(2).removeprefix("node:")
                for part in imp.group(1).split(","):
                    a, _, b = part.strip().partition(" as ")
                    if a.strip():
                        self.aliases[(ns.split(".")[0], (b or a).strip())] = f"{mod}.{a.strip()}"
                continue
            if body < 0:
                continue
            if re.match(r"^(?:declare\s+)?global\b", head):
                self._index(sc, sc.statements(body + 1, e - 1), "")
                continue
            m = _DECL_RE.match(head)
            if not m:
                continue
            kind, name = m.group(1), m.group(2).strip("\"'").removeprefix("node:")
            if kind in ("interface", "class"):
                self.index.setdefault(name, []).append((ns, sc, sc.statements(body + 1, e - 1), head))
            elif kind in ("namespace", "module"):
                self._index(sc, sc.statements(body + 1, e - 1), f"{ns}.{name}" if ns else name)

    @staticmethod
    def _heritage(head: str) -> list[str]:
        d = _DECL_RE.match(head)
        if d:                                 # skip the type parameters: <T extends X = Y> is not heritage
            i = d.end()
            while i < len(head) and head[i].isspace():
                i += 1
            if i < len(head) and head[i] == "<":
                depth = 0
                for j in range(i, len(head)):
                    depth += {"<": 1, ">": -1}.get(head[j], 0)
                    if depth == 0:
                        i = j + 1
                        break
            head = head[i:]
        m = re.search(r"\b(?:extends|implements)\b(.*)$", head, re.S)
        if not m:
            return []
        out, depth, cur = [], 0, ""
        for c in re.sub(r"\bimplements\b", ",", m.group(1)):
            if c == "<":
                depth += 1
            elif c == ">":
                depth -= 1
            elif c == "," and depth == 0:
                out.append(cur.strip())
                cur = ""
                continue
            if depth == 0 and c not in "<>":
                cur += c
        out.append(cur.strip())
        return [o for o in out if o and re.fullmatch(r"[\w$.]+", o)]

    def _inherit(self, ds, rel: str, head: str, name: str, module: str, cls: str, out: list[ApiRecord],
                 have: set[str], depth: int, ctx: str = "") -> None:
        """Add the members `cls` inherits. `module`: where the records belong (the derived class's module);
        `ctx`: the namespace the current base was declared in (resolves its own aliases and bases)."""
        if depth > 3:
            return
        ctx = ctx or module
        bases = self._heritage(head)
        for ns, sc, members, h in self.index.get(name, []):      # declaration merging: interface X + class X
            if ns in (ctx, "") and h != head:
                bases += [b for b in self._heritage(h) if b not in bases]
        for base in bases:
            base = self.aliases.get((ctx.split(".")[0], base.split(".")[0]), base.split(".")[0]) + \
                ("." + base.split(".", 1)[1] if "." in base else "")
            parts = base.split(".")
            short, qual = parts[-1], parts[0] if len(parts) > 1 else ""
            cands = self.index.get(short, [])
            pick = [c for c in cands if qual and qual in c[0].split(".")] or \
                [c for c in cands if c[0].split(".")[0] == ctx.split(".")[0]] or cands[:1]
            for ns, sc, members, h in pick[:1]:
                added = self._members(ds, sc, getattr(sc, "rel", rel), members, module, cls, out,
                                      inherited_from=base, skip=have)
                have |= added
                self._inherit(ds, rel, h, short, module, cls, out, have, depth + 1, ns or ctx)

    def _members(self, ds, sc: _Scanner, rel: str, members: list, module: str, cls: str, out: list[ApiRecord],
                 inherited_from: str = "", skip: Optional[set] = None) -> set[str]:
        names: set[str] = set()
        skip = skip or set()
        for head, doc, s, e, body in members:
            if re.match(r"^(private|protected)\b", head) or head.startswith("#"):
                continue
            mm = _MEMBER_RE.match(head)
            if not mm:
                continue
            name = mm.group(1)
            if name in ("constructor", "new") or name.startswith(("_", "[")) or name in skip:
                continue
            is_call = mm.group(4) == "(" or bool(re.match(r"^[^:]*:\s*(?:<[^>]*>\s*)?\([^)]*\)\s*=>", head))
            kind = "method" if is_call else "property"
            static = bool(re.match(r"^(?:\w+\s+)*static\b", head))
            rec = self._add(ds, out, module, f"{cls}.{name}" if cls else name,
                            kind if cls else ("function" if is_call else "constant"), head,
                            clean_comment(doc) if doc else "", rel, sc.line(s), parent=cls, static=static)
            rec.inherited_from = inherited_from
            names.add(name)
        return names

    def _add(self, ds, out: list[ApiRecord], module: str, scoped: str, kind: str, head: str, cmt: str, rel: str,
             line: int, parent: str = "", params: Optional[list[str]] = None, static: bool = False) -> ApiRecord:
        sig = _squash(head)
        first = next((l.strip() for l in cmt.splitlines() if l.strip() and not l.strip().startswith("@")), "")
        deprecated = bool(re.search(r"(?m)^\s*@deprecated\b", cmt))
        rec = self.build(ds, module, scoped, kind=kind, signature=sig,
                         parameters=params if params is not None else (_params(head) if kind in ("function", "method") else []),
                         return_type=_return_type(head) if kind in ("function", "method") else "",
                         purpose=first[:240], purpose_origin="source_comment" if first else "", doc=cmt[:DOC_LIMIT],
                         parent=parent, prerequisites=[parent] if parent and kind in ("method", "property") else [],
                         deprecated=deprecated, exported=True, export_evidence="export_statement",
                         source_path=rel, source_line=line,
                         evidence=self.code_evidence(sig[:200], rel, line, first[:240], "source_comment"),
                         confidence=round(0.5 + (0.2 if first else 0), 2))
        if static:
            rec.selection_reasons = []
        out.append(rec)
        return rec


def jsdoc_examples(text: str, limit: int = 400) -> list[str]:
    """Code from @example blocks and ``` fences inside JSDoc comments (Node's typings carry the docs' examples)."""
    out = []
    bodies = [clean_comment("/**" + m.group(1) + "*/") for m in re.finditer(r"/\*\*(.*?)\*/", text, re.S)] \
        if "/**" in text else [text]                  # raw source, or an already cleaned doc comment
    for body in bodies:
        for code in re.findall(r"```\w*\n(.*?)```", body, re.S):
            out.append(code.strip())
        for ex in re.findall(r"@example\s*\n?(.*?)(?=\n\s*@\w|\Z)", body, re.S):
            if "```" not in ex:
                out.append(ex.strip())
        if len(out) >= limit:
            break
    return [o for o in out if o][:limit]


__all__: list[Any] = ["TypeScriptExtractor", "jsdoc_examples"]
