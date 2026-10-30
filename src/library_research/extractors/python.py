"""Python public API extraction with the stdlib `ast` module. Nothing is imported or executed.

Rules
* Names starting with "_" are private, except __init__ (folded into the class as its constructor
  signature) and protocol dunders (iteration, context manager, call, container) -> kind="protocol".
* If a module defines __all__, only those top-level names are public.
* Module-level UPPER_CASE assignments are constants, Enum subclasses are enums,
  `X: TypeAlias = ...` / `type X = ...` are type aliases.
* export_evidence records *why* a name is public: package_root | __all__ | public_module.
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


class PythonExtractor(FunctionExtractor):
    language = "python"
    SKIP_FILES = re.compile(r"^(test_.*|.*_test|conftest|setup)\.py$")
    PROTOCOL = {"__iter__", "__next__", "__aiter__", "__anext__", "__enter__", "__exit__", "__aenter__",
                "__aexit__", "__call__", "__len__", "__getitem__", "__setitem__", "__delitem__",
                "__contains__", "__await__"}
    ENUM_BASES = {"Enum", "IntEnum", "StrEnum", "Flag", "IntFlag"}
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
        self.coverage["files_found"] = len(files)
        for path in files:
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            except (OSError, UnicodeDecodeError, SyntaxError, ValueError) as exc:
                self.coverage["files_failed"].append(f"{self.rel(doc_set, path)}: {type(exc).__name__}")
                continue
            self.coverage["files_parsed"] += 1
            parts = list(path.relative_to(base).with_suffix("").parts) if path != base else [path.stem]
            if parts and parts[-1] == "__init__":
                parts.pop()
            module = ".".join(parts) or doc_set.library
            if any(isinstance(n, ast.FunctionDef) and n.name == "__getattr__" for n in tree.body):
                self.coverage["unsupported_features"].append(
                    f"{module} defines module-level __getattr__: lazily exported names are invisible to static analysis")
            ctx = {"doc_set": doc_set, "module": module, "path": path, "all": self._dunder_all(tree),
                   "reexports": reexports, "is_root": is_pkg and path == root / "__init__.py",
                   "public_module": not any(p.startswith("_") for p in parts), "records": records, "seen": seen}
            self._visit(tree.body, ctx, None)
        return records

    # ---- module-level facts ----------------------------------------------------------
    @staticmethod
    def _flatten(nodes: Iterable[ast.stmt]) -> Iterable[ast.stmt]:
        """Descend into if/try/with/for so conditionally defined APIs are found."""
        for n in nodes:
            if isinstance(n, (ast.If, ast.With, ast.AsyncWith, ast.For, ast.While)):
                yield from PythonExtractor._flatten(n.body)
                yield from PythonExtractor._flatten(getattr(n, "orelse", []))
            elif isinstance(n, ast.Try):
                yield from PythonExtractor._flatten(n.body)
                for h in n.handlers:
                    yield from PythonExtractor._flatten(h.body)
                yield from PythonExtractor._flatten(n.orelse + n.finalbody)
            else:
                yield n

    @staticmethod
    def _dunder_all(tree: ast.Module) -> Optional[set[str]]:
        names: Optional[set[str]] = None
        for n in tree.body:
            targets = n.targets if isinstance(n, ast.Assign) else \
                [n.target] if isinstance(n, (ast.AugAssign, ast.AnnAssign)) else []
            if any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets) and isinstance(
                    getattr(n, "value", None), (ast.List, ast.Tuple)):
                names = (names or set()) | {e.value for e in n.value.elts
                                            if isinstance(e, ast.Constant) and isinstance(e.value, str)}
        return names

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

    @staticmethod
    def _deprecated(node: ast.AST, doc: str, decorators: list[str]) -> bool:
        if any("deprecated" in d.lower() for d in decorators):
            return True
        if re.search(r"(?im)^\s*(\.\. deprecated::|deprecated\b)", doc):
            return True
        if isinstance(node, ast.ClassDef):   # a warning inside one method must not deprecate the class
            return False
        return any(isinstance(n, ast.Name) and n.id in {"DeprecationWarning", "PendingDeprecationWarning"}
                   for n in ast.walk(node))

    def _visit(self, nodes: Iterable[ast.stmt], ctx: dict, enclosing: Optional[tuple[str, bool, str]]) -> None:
        ds: SourceSet = ctx["doc_set"]
        rel = self.rel(ds, ctx["path"])
        for node in self._flatten(nodes):
            if enclosing is None and (isinstance(node, (ast.Assign, ast.AnnAssign)) or type(node).__name__ == "TypeAlias"):
                self._visit_assignment(node, ctx, rel)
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
                          purpose=purpose, purpose_origin="docstring" if doc else "", exported=exported,
                          export_evidence=export_ev, deprecated=self._deprecated(node, doc, decos),
                          confidence=round(0.45 + (0.3 if doc else 0) + (0.1 if exported else 0), 2))
            if isinstance(node, ast.ClassDef):
                bases = {ast.unparse(b).split(".")[-1] for b in node.bases}
                kind = "enum" if bases & self.ENUM_BASES else "class"
                params, sig = self._class_ctor(node) if kind == "class" else ([], "")
                self._add(ctx, self.build(ds, ctx["module"], scoped, kind=kind, signature=sig, parameters=params,
                                          constructors=[sig] if sig else [],
                                          evidence=self.code_evidence(f"class {node.name}{sig}", rel, node.lineno,
                                                                      purpose, "docstring"), **common))
                if kind == "class":
                    self._visit(node.body, ctx, (scoped, exported, export_ev))
                continue
            last = [d.split(".")[-1] for d in decos]
            if any(x in ("setter", "deleter") for x in last):
                continue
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

    @staticmethod
    def _first_line(doc: str) -> str:
        return next((l.strip()[:240] for l in doc.splitlines() if l.strip()), "")
