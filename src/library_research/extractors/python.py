"""Python public API extraction with the stdlib `ast` module. Nothing is imported or executed.

Rules
* Names starting with "_" are private, except __init__ (folded into the class as its constructor
  signature) and protocol dunders (iteration, context manager, call, container) -> kind="protocol".
* If a module defines __all__, only those top-level names are public.
* Module-level UPPER_CASE assignments are constants, Enum subclasses are enums,
  `X: TypeAlias = ...` / `type X = ...` are type aliases.
* export_evidence records *why* a name is public: package_root | __all__ | public_module.
* For a package, names are public only where the package really exposes them: re-exports are followed
  through the import graph (python_surface.ModuleGraph), each record gets the shortest public path
  (pandas.core.frame.DataFrame -> pandas.DataFrame, `defined_in` keeps the real module), names not
  reachable from any public namespace get exported=False, and public classes receive the members they
  inherit from (private) base classes (DataFrame.head from NDFrame).
* `@overload` stubs are skipped (the implementation is the one API item); exception classes get
  kind="exception"; class-level aliases (`agg = aggregate`) and accessor/property objects
  (`str = CachedAccessor(...)`, `index = AxisProperty(...)`) are members too.
"""
from __future__ import annotations

import ast
import copy
import re
from pathlib import Path
from typing import Iterable, Optional

from ..models import ApiRecord, SourceSet
from ..util import iter_files, safe_read_text
from .base import FunctionExtractor
from .python_surface import ModuleGraph, dunder_all, flatten


DOC_LIMIT = 2500   # characters of each docstring kept for lecture material


class PythonExtractor(FunctionExtractor):
    language = "python"
    SKIP_FILES = re.compile(r"^(test_.*|.*_test|conftest|setup)\.py$")
    PROTOCOL = {"__iter__", "__next__", "__aiter__", "__anext__", "__enter__", "__exit__", "__aenter__",
                "__aexit__", "__call__", "__len__", "__getitem__", "__setitem__", "__delitem__",
                "__contains__", "__await__"}
    ENUM_BASES = {"Enum", "IntEnum", "StrEnum", "Flag", "IntFlag"}
    EXC_BASES = {"Exception", "BaseException", "Warning"}
    CONST_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")

    def get_functions(self, doc_set: SourceSet) -> list[ApiRecord]:
        root = Path(doc_set.api_root or doc_set.source_root or "")
        if not root.exists():
            raise ValueError("PythonExtractor needs an existing api_root/source_root.")
        is_pkg = root.is_dir() and (root / "__init__.py").is_file()
        if root.is_file():
            files = [] if root.is_symlink() else [root]
        else:
            files = [p for p in iter_files(root, (".py",), skipped=self.coverage["symlinks_skipped"])
                     if not self.SKIP_FILES.match(p.name)]
        base = root.parent if (root.is_file() or is_pkg) else root
        reexports = self._reexports(root / "__init__.py", root) if is_pkg else set()
        records: list[ApiRecord] = []
        seen: set[tuple[str, str, str]] = set()
        self.graph = ModuleGraph()
        self.coverage["files_found"] = len(files)
        for path in files:
            try:
                if path.stat().st_size > 2_000_000:
                    self.coverage["files_skipped_too_large"].append(self.rel(doc_set, path))
                    continue
                text = path.read_text(encoding="utf-8")
                tree = ast.parse(text, filename=str(path))
            except (OSError, UnicodeDecodeError, SyntaxError, ValueError) as exc:
                self.coverage["files_failed"].append(f"{self.rel(doc_set, path)}: {type(exc).__name__}")
                continue
            self.coverage["files_parsed"] += 1
            parts = list(path.relative_to(base).with_suffix("").parts) if path != base else [path.stem]
            if parts and parts[-1] == "__init__":
                parts.pop()
            module = ".".join(parts) or doc_set.library
            self.graph.add(tree, module, path.name == "__init__.py")
            if any(isinstance(n, ast.FunctionDef) and n.name == "__getattr__" for n in tree.body):
                self.coverage["unsupported_features"].append(
                    f"{module} defines module-level __getattr__: lazily exported names are invisible to static analysis")
            ctx = {"doc_set": doc_set, "module": module, "path": path, "all": self._dunder_all(tree),
                   "lines": text.splitlines(),
                   "reexports": reexports, "is_root": is_pkg and path == root / "__init__.py",
                   "public_module": not any(p.startswith("_") for p in parts), "records": records, "seen": seen}
            self._visit(tree.body, ctx, None)
        if is_pkg:
            # Matching re-exports by bare name used to give e.g. the interchange-protocol DataFrame the real
            # DataFrame's status; following the import graph does not.
            aliases = self.graph.public_aliases(root.name)
            records += self.graph.inherited_members(records, aliases)
            self.graph.apply_aliases(records, aliases, doc_set)   # none reachable -> no_public_surface warning
        return records

    # ---- module-level facts ----------------------------------------------------------
    _flatten = staticmethod(flatten)
    _dunder_all = staticmethod(dunder_all)

    @classmethod
    def _reexports(cls, init: Path, root: Path) -> set[str]:
        try:
            tree = ast.parse(safe_read_text(init, root))
        except (SyntaxError, ValueError):
            return set()
        names = set(cls._dunder_all(tree) or ())
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom):
                names |= {a.asname or a.name for a in n.names if a.name != "*"}
        return names

    @staticmethod
    def _export_status(ctx: dict, name: str) -> tuple[bool, str]:
        if name in ctx["reexports"] or ctx["is_root"]:
            return True, "package_root"
        if ctx["all"] is not None and name in ctx["all"]:
            return True, "__all__"
        if ctx["public_module"]:
            return True, "public_module"
        return False, ""

    # ---- declarations --------------------------------------------------------------
    @staticmethod
    def _signature(node: ast.FunctionDef | ast.AsyncFunctionDef, drop_first: bool) -> tuple[list[str], str, str]:
        args = copy.copy(node.args)
        if drop_first:
            if args.posonlyargs and args.posonlyargs[0].arg in ("self", "cls"):
                args.posonlyargs = args.posonlyargs[1:]
            elif not args.posonlyargs and args.args and args.args[0].arg in ("self", "cls"):
                args.args = args.args[1:]
        names = [a.arg for a in args.posonlyargs + args.args]
        if args.vararg:
            names.append("*" + args.vararg.arg)
        names += [a.arg for a in args.kwonlyargs]
        if args.kwarg:
            names.append("**" + args.kwarg.arg)
        try:
            ret = ast.unparse(node.returns) if node.returns else ""
            return names, f"({ast.unparse(args)})" + (f" -> {ret}" if ret else ""), ret
        except Exception:
            return names, "(" + ", ".join(names) + ")", ""

    # numpydoc / Google section headers: text after the first one documents parameters, returns, examples
    _SECTION_RE = re.compile(r"(?m)^(?:(?:Parameters|Returns|Yields|Raises|Warns|See Also|Notes|Examples|Attributes|"
                             r"Methods|Other Parameters|References)\s*\n[-=~]{3,}|"
                             r"(?:Args|Arguments|Returns|Raises|Yields|Examples?|Notes?|Attributes):[ \t]*$)")
    # a deprecation note about one parameter / input form / behaviour does not deprecate the whole API
    _PARTIAL_RE = re.compile(r"\b(?:keywords?|arguments?|parameters?|params?|kwargs?|passing|returning|options?|"
                             r"behaviou?r|support(?:ed)? for|when|if|default|inputs?|values? of|dtype)\b", re.I)
    _DEPRECATION_WARNINGS = re.compile(r"\b(?:Pending)?DeprecationWarning\b")

    @classmethod
    def _deprecated(cls, node: ast.AST, doc: str, decorators: list[str]) -> bool:
        """Deprecated as a whole, judged conservatively (a false "deprecated" drops a core API from the list):
        * a decorator named `deprecated` / `deprecate` (warnings.deprecated, typing_extensions.deprecated);
        * a `.. deprecated::` directive or a line starting "Deprecated" in the summary part of the docstring
          (before Parameters/Returns/...), unless it talks about a parameter, input form or behaviour
          (pandas: "Returning a tuple from a callable is deprecated" on DataFrame.iloc);
        * for functions, an *unconditional* top-level warnings.warn(..., DeprecationWarning) - a warning inside
          `if method is not None:` deprecates a parameter, not the function (DataFrame.fillna)."""
        if any(re.fullmatch(r"deprecated?", d.split("(")[0].split(".")[-1], re.I) for d in decorators):
            return True
        if doc:
            m = cls._SECTION_RE.search(doc)
            head = doc[:m.start()] if m else doc
            for d in re.finditer(r"(?m)^(?:\.\. deprecated::|deprecated\b)[^\n]*(?:\n(?:[ \t]+[^\n]*|[ \t]*)(?=\n|$))*",
                                 head, re.I):
                note = re.sub(r"^\.\. deprecated::\s*[\w.]*", "", d.group(0), flags=re.I)
                if not cls._PARTIAL_RE.search(note):
                    return True
        if isinstance(node, ast.ClassDef):   # a warning inside one method must not deprecate the class
            return False
        for stmt in getattr(node, "body", []):
            call = stmt.value if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call) else None
            if call is None or ast.unparse(call.func).split(".")[-1] not in ("warn", "warn_explicit"):
                continue
            text = ast.unparse(call)
            if cls._DEPRECATION_WARNINGS.search(text) or ("FutureWarning" in text and "deprecat" in text.lower()):
                return True
        return False

    def _visit(self, nodes: Iterable[ast.stmt], ctx: dict, enclosing: Optional[tuple[str, bool, str]]) -> None:
        ds: SourceSet = ctx["doc_set"]
        rel = self.rel(ds, ctx["path"])
        for node in self._flatten(nodes):
            if enclosing is None and (isinstance(node, (ast.Assign, ast.AnnAssign)) or type(node).__name__ == "TypeAlias"):
                self._visit_assignment(node, ctx, rel)
                continue
            if enclosing is not None and isinstance(node, (ast.Assign, ast.AnnAssign)):
                self._visit_class_assignment(node, ctx, rel, enclosing)
                continue
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            is_protocol = enclosing is not None and node.name in self.PROTOCOL
            if node.name.startswith("_") and not is_protocol:
                continue
            if enclosing is None and ctx["all"] is not None and node.name not in ctx["all"]:
                continue
            decos = [ast.unparse(d) for d in node.decorator_list]
            doc = ast.get_docstring(node) or ""
            purpose = self._first_line(doc)
            scoped = f"{enclosing[0]}.{node.name}" if enclosing else node.name
            exported, export_ev = (enclosing[1], enclosing[2]) if enclosing else self._export_status(ctx, node.name)
            common = dict(parent=enclosing[0] if enclosing else "", source_path=rel, source_line=node.lineno,
                          purpose=purpose, purpose_origin="docstring" if doc else "", doc=doc[:DOC_LIMIT],
                          exported=exported,
                          export_evidence=export_ev, deprecated=self._deprecated(node, doc, decos),
                          confidence=round(0.45 + (0.3 if doc else 0) + (0.1 if exported else 0), 2))
            if isinstance(node, ast.ClassDef):
                written = [ast.unparse(b) for b in node.bases if not isinstance(b, ast.Starred)]
                bases = {b.split("[")[0].split(".")[-1] for b in written}
                kind = ("enum" if bases & self.ENUM_BASES else
                        "exception" if any(b in self.EXC_BASES or b.endswith(("Error", "Exception", "Warning"))
                                           for b in bases) else "class")
                params, sig = self._class_ctor(node) if kind in ("class", "exception") else ([], "")
                self._add(ctx, self.build(ds, ctx["module"], scoped, kind=kind, signature=sig, parameters=params,
                                          constructors=[sig] if sig else [], bases=written,
                                          evidence=self.code_evidence(f"class {node.name}{sig}", rel, node.lineno,
                                                                      purpose, "docstring"), **common))
                if kind in ("class", "exception"):
                    self._visit(node.body, ctx, (scoped, exported, export_ev))
                    self._instance_attributes(node, ctx, rel, (scoped, exported, export_ev))
                continue
            last = [d.split("(")[0].split(".")[-1] for d in decos]
            if any(x in ("setter", "deleter", "overload") for x in last):
                continue   # @overload stubs: the implementation below them is the one API item
            is_prop = any(x in ("property", "cached_property") for x in last)
            params, sig, ret = self._signature(node, bool(enclosing) and "staticmethod" not in last)
            kind = "protocol" if is_protocol else "property" if is_prop else "method" if enclosing else "function"
            self._add(ctx, self.build(ds, ctx["module"], scoped, kind=kind, signature=sig, parameters=params,
                                      return_type=ret, prerequisites=[enclosing[0]] if enclosing else [],
                                      evidence=self.code_evidence(f"def {node.name}{sig}", rel, node.lineno,
                                                                  purpose, "docstring"), **common))

    def _visit_assignment(self, node: ast.stmt, ctx: dict, rel: str) -> None:
        ds: SourceSet = ctx["doc_set"]
        if type(node).__name__ == "TypeAlias":          # Python 3.12 `type X = ...`
            name, kind, value = node.name.id, "type_alias", node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name, value = node.target.id, node.value
            kind = "type_alias" if ast.unparse(node.annotation).split(".")[-1] == "TypeAlias" else "constant"
            if kind == "constant" and not self.CONST_RE.match(name):
                return
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name, kind, value = node.targets[0].id, "constant", node.value
            if not self.CONST_RE.match(name):
                return
        else:
            return
        if name.startswith("_") or (ctx["all"] is not None and name not in ctx["all"]):
            return
        exported, export_ev = self._export_status(ctx, name)
        try:
            text = ast.unparse(value) if value is not None else ""
        except Exception:
            text = ""
        sig = f"= {text[:80]}" if text else ""
        self._add(ctx, self.build(ds, ctx["module"], name, kind=kind, signature=sig, source_path=rel,
                                  source_line=node.lineno, exported=exported, export_evidence=export_ev,
                                  evidence=self.code_evidence(f"{name} {sig}".strip(), rel, node.lineno, "", ""),
                                  confidence=0.5 if exported else 0.4))

    ACCESSOR_CALL = re.compile(r"(?:^|\.)(?:\w*Property|property|cached_property|cache_readonly|\w*Accessor|"
                               r"\w*accessor|\w*Descriptor)$")

    def _visit_class_assignment(self, node: ast.stmt, ctx: dict, rel: str, enclosing: tuple[str, bool, str]) -> None:
        """`agg = aggregate` (method alias), `index = AxisProperty(...)`, `str = CachedAccessor(...)`."""
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        value = node.value
        if value is None or len(targets) != 1 or not isinstance(targets[0], ast.Name):
            return
        name = targets[0].id
        if name.startswith("_"):
            return
        ds: SourceSet = ctx["doc_set"]
        scoped = f"{enclosing[0]}.{name}"
        common = dict(parent=enclosing[0], prerequisites=[enclosing[0]], source_path=rel, source_line=node.lineno,
                      exported=enclosing[1], export_evidence=enclosing[2])
        if isinstance(value, ast.Name):
            target = ctx.setdefault("index", {}).get((ctx["module"], f"{enclosing[0]}.{value.id}"))
            if target is None or target.kind not in ("method", "property"):
                return
            self._add(ctx, self.build(ds, ctx["module"], scoped, kind=target.kind, signature=target.signature,
                                      parameters=list(target.parameters), return_type=target.return_type,
                                      purpose=target.purpose or f"Alias of {target.name}.",
                                      purpose_origin=target.purpose_origin or "declaration",
                                      deprecated=target.deprecated, confidence=target.confidence,
                                      evidence=self.code_evidence(f"{name} = {value.id}", rel, node.lineno,
                                                                  f"Alias of {target.name}.", "declaration")[:1],
                                      **common))
        elif isinstance(value, ast.Call) and self.ACCESSOR_CALL.search(ast.unparse(value.func)):
            doc = next((a.value for a in value.args + [k.value for k in value.keywords]
                        if isinstance(a, ast.Constant) and isinstance(a.value, str) and len(a.value) > 25), "")
            purpose = self._first_line(doc)
            self._add(ctx, self.build(ds, ctx["module"], scoped, kind="property",
                                      signature=f"= {ast.unparse(value.func)}(...)", purpose=purpose,
                                      purpose_origin="docstring" if purpose else "",
                                      confidence=0.55 if purpose else 0.45,
                                      evidence=self.code_evidence(f"{name} = {ast.unparse(value)[:120]}", rel,
                                                                  node.lineno, purpose, "docstring"), **common))

    def _instance_attributes(self, cls: ast.ClassDef, ctx: dict, rel: str, enclosing: tuple[str, bool, str]) -> None:
        """Documented public attributes set in __init__ (`self.status_code = None`), read by users as
        `r.status_code`. Only attributes with a `#:` comment above (Sphinx autodoc style), a string literal right
        below, or a mention in the class docstring count: undocumented ones are implementation state."""
        init = next((n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "__init__"), None)
        if init is None:
            return
        cls_doc = ast.get_docstring(cls) or ""
        ds: SourceSet = ctx["doc_set"]
        body = list(self._flatten(init.body))
        for i, stmt in enumerate(body):
            targets = stmt.targets if isinstance(stmt, ast.Assign) else \
                [stmt.target] if isinstance(stmt, ast.AnnAssign) else []
            for t in targets:
                if not (isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self"):
                    continue
                name = t.attr
                scoped = f"{enclosing[0]}.{name}"
                if name.startswith("_") or (ctx["module"], scoped) in ctx.setdefault("index", {}):
                    continue
                purpose = self._attribute_comment(ctx.get("lines", []), stmt.lineno)
                nxt = body[i + 1] if i + 1 < len(body) else None
                if not purpose and isinstance(nxt, ast.Expr) and isinstance(nxt.value, ast.Constant) \
                        and isinstance(nxt.value.value, str):
                    purpose = self._first_line(nxt.value.value)
                if not purpose and not re.search(rf"(?<![\w.]){re.escape(name)}\b", cls_doc):
                    continue
                try:
                    value = ast.unparse(stmt.value)[:60] if stmt.value is not None else ""
                except Exception:
                    value = ""
                self._add(ctx, self.build(ds, ctx["module"], scoped, kind="property", signature=f"self.{name} = {value}",
                                          parent=enclosing[0], prerequisites=[enclosing[0]], source_path=rel,
                                          source_line=stmt.lineno, purpose=purpose,
                                          purpose_origin="source_comment" if purpose else "",
                                          exported=enclosing[1], export_evidence=enclosing[2],
                                          confidence=0.5 if purpose else 0.4,
                                          evidence=self.code_evidence(f"self.{name} = {value}", rel, stmt.lineno,
                                                                      purpose, "source_comment")))

    @staticmethod
    def _attribute_comment(lines: list[str], lineno: int) -> str:
        """Text of the `#:` comment block directly above line `lineno` (1-based)."""
        out: list[str] = []
        i = lineno - 2
        while 0 <= i < len(lines) and lines[i].strip().startswith("#:"):
            out.insert(0, lines[i].strip()[2:].strip())
            i -= 1
        return " ".join(out)[:240]

    def _class_ctor(self, node: ast.ClassDef) -> tuple[list[str], str]:
        init = next((n for n in node.body if isinstance(n, ast.FunctionDef) and n.name == "__init__"), None)
        if init is not None:
            params, sig, _ = self._signature(init, True)
            return params, sig.split(" -> ")[0]
        if any("dataclass" in ast.unparse(d) for d in node.decorator_list):
            names = [n.target.id for n in node.body if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)]
            return names, "(" + ", ".join(names) + ")"
        return [], ""

    @staticmethod
    def _add(ctx: dict, rec: ApiRecord) -> None:
        key = (rec.module, rec.name, rec.signature)
        if key not in ctx["seen"]:
            ctx["seen"].add(key)
            ctx["records"].append(rec)
            ctx.setdefault("index", {})[(rec.module, rec.name)] = rec

    @staticmethod
    def _first_line(doc: str) -> str:
        return next((l.strip()[:240] for l in doc.splitlines() if l.strip()), "")
