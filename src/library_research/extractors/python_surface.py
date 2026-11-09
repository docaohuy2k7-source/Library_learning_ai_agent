"""Python public surface from the import graph: which module really defines a name, the shortest public
path to it (pandas.core.frame.DataFrame -> pandas.DataFrame), and members inherited by public classes.
Built from ASTs only; nothing is imported or executed."""
from __future__ import annotations

import ast
from collections import defaultdict
from typing import Iterable, Optional

from ..models import ApiRecord, SourceSet
from ..util import short_name


def flatten(nodes: Iterable[ast.stmt]) -> Iterable[ast.stmt]:
    """Descend into if/try/with/for so conditionally defined APIs are found."""
    for n in nodes:
        if isinstance(n, (ast.If, ast.With, ast.AsyncWith, ast.For, ast.While)):
            yield from flatten(n.body)
            yield from flatten(getattr(n, "orelse", []))
        elif isinstance(n, ast.Try):
            yield from flatten(n.body)
            for h in n.handlers:
                yield from flatten(h.body)
            yield from flatten(n.orelse + n.finalbody)
        else:
            yield n


def dunder_all(tree: ast.Module) -> Optional[set[str]]:
    names: Optional[set[str]] = None
    for n in tree.body:
        targets = n.targets if isinstance(n, ast.Assign) else [n.target] if isinstance(n, (ast.AugAssign, ast.AnnAssign)) else []
        if any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets) and isinstance(
                getattr(n, "value", None), (ast.List, ast.Tuple)):
            names = (names or set()) | {e.value for e in n.value.elts
                                        if isinstance(e, ast.Constant) and isinstance(e.value, str)}
    return names


class ModuleGraph:
    """Import graph of one Python package, built from ASTs (nothing is imported or executed).

    Answers: which module really defines `name` (following `from x import y`, relative imports, `*`),
    what the shortest public path to it is (pandas.core.frame.DataFrame -> pandas.DataFrame), and which
    base-class members a public class inherits (DataFrame.head from NDFrame).
    """
    _flatten = staticmethod(flatten)
    _dunder_all = staticmethod(dunder_all)

    def __init__(self) -> None:
        self._mods: dict[str, dict] = {}

    def add(self, tree: ast.Module, module: str, is_init: bool) -> None:
        self._mods[module] = self._module_info(tree, module, is_init)

    @staticmethod
    def _abs_module(module: str, is_init: bool, target: Optional[str], level: int) -> Optional[str]:
        if level == 0:
            return target
        pkg = module.split(".") if is_init else module.split(".")[:-1]
        if level - 1 > len(pkg):
            return None
        base = pkg[:len(pkg) - (level - 1)]
        return ".".join(base + ([target] if target else [])) or None

    def _module_info(self, tree: ast.Module, module: str, is_init: bool) -> dict:
        defined: set[str] = set()
        imports: dict[str, tuple[str, str]] = {}
        star: list[str] = []
        for n in self._flatten(tree.body):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                defined.add(n.name)
            elif isinstance(n, ast.Assign):
                defined |= {t.id for t in n.targets if isinstance(t, ast.Name)}
            elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
                defined.add(n.target.id)
            elif isinstance(n, ast.ImportFrom):
                src = self._abs_module(module, is_init, n.module, n.level or 0)
                if not src:
                    continue
                for a in n.names:
                    if a.name == "*":
                        star.append(src)
                    else:
                        imports[a.asname or a.name] = (src, a.name)
        return {"defined": defined, "imports": imports, "star": star, "all": self._dunder_all(tree),
                "is_init": is_init}

    def _exports(self, mod: str, depth: int = 0) -> set[str]:
        info = self._mods.get(mod)
        if info is None or depth > 8:
            return set()
        if info["all"] is not None:
            return set(info["all"])
        names = {n for n in info["defined"] if not n.startswith("_")}
        if info["is_init"]:   # a package __init__ exposes what it imports; a plain module does not
            names |= {n for n in info["imports"] if not n.startswith("_")}
            for s in info["star"]:
                names |= self._exports(s, depth + 1)
        return names

    def resolve(self, mod: str, name: str, depth: int = 0) -> Optional[tuple[str, str]]:
        """Follow imports until the module that defines `name`."""
        info = self._mods.get(mod)
        if info is None or depth > 12:
            return None
        if name in info["defined"]:
            return mod, name
        if name in info["imports"]:
            src, real = info["imports"][name]
            return self.resolve(src, real, depth + 1)
        for s in info["star"]:
            if name in self._exports(s):
                hit = self.resolve(s, name, depth + 1)
                if hit:
                    return hit
        return None

    def public_aliases(self, root_pkg: str) -> dict[tuple[str, str], tuple[str, str, str]]:
        """(defining module, name) -> (shortest public module, public name, export evidence)."""
        best: dict[tuple[str, str], tuple[tuple, str, str, str]] = {}
        for mod, info in self._mods.items():
            parts = mod.split(".")
            if any(p.startswith("_") for p in parts):
                continue
            for name in self._exports(mod):
                if name.startswith("_"):
                    continue
                target = self.resolve(mod, name)
                if target is None:
                    continue
                ev = ("package_root" if mod == root_pkg else
                      "__all__" if info["all"] is not None and name in info["all"] else "public_module")
                key = (len(parts), ev == "public_module", mod != target[0], mod)
                if target not in best or key < best[target][0]:
                    best[target] = (key, mod, name, ev)
        return {t: (mod, name, ev) for t, (_, mod, name, ev) in best.items()}

    def _resolve_class(self, decl: ApiRecord, base: str, classes: dict, by_short: dict) -> Optional[ApiRecord]:
        base = base.split("[")[0]
        short = base.split(".")[-1]
        hit = self.resolve(decl.module, short)
        if hit is None and "." in base:   # `indexing.IndexingMixin` where `indexing` is an imported module
            imp = self._mods.get(decl.module, {}).get("imports", {}).get(base.split(".")[0])
            if imp:
                hit = self.resolve(f"{imp[0]}.{imp[1]}", short)
        if hit in classes:
            return classes[hit]
        cands = by_short.get(short, [])
        return cands[0] if len(cands) == 1 else None

    def inherited_members(self, records: list[ApiRecord], aliases: dict) -> list[ApiRecord]:
        """Learners call df.head(), not NDFrame.head(): copy base-class members onto public classes."""
        from dataclasses import replace
        classes = {(r.module, r.name): r for r in records if r.kind in ("class", "exception") and not r.parent}
        by_short: dict[str, list[ApiRecord]] = defaultdict(list)
        for c in classes.values():
            by_short[c.name].append(c)
        members: dict[tuple[str, str], list[ApiRecord]] = defaultdict(list)
        for r in records:
            if r.parent and "." not in r.parent:
                members[(r.module, r.parent)].append(r)
        out: list[ApiRecord] = []
        for key, cls in classes.items():
            alias = aliases.get(key)
            if cls.kind != "class" or alias is None or alias[0].count(".") > 2:
                continue
            own = {short_name(m.name) for m in members[key]}
            queue, visited = [(cls, b) for b in cls.bases], {key}
            while queue:
                decl, b = queue.pop(0)
                base = self._resolve_class(decl, b, classes, by_short)
                if base is None or (base.module, base.name) in visited:
                    continue
                visited.add((base.module, base.name))
                for m in members[(base.module, base.name)]:
                    s = short_name(m.name)
                    if s in own:
                        continue
                    own.add(s)
                    out.append(replace(m, module=cls.module, name=f"{cls.name}.{s}", parent=cls.name, prerequisites=[cls.name],
                                       inherited_from=f"{base.module}.{base.name}", evidence=list(m.evidence),
                                       examples=[], selection_reasons=[], parameters=list(m.parameters),
                                       constructors=list(m.constructors), exported=cls.exported,
                                       export_evidence=cls.export_evidence))
                queue += [(base, bb) for bb in base.bases]
        return out

    @staticmethod
    def apply_aliases(records: list[ApiRecord], aliases: dict, doc_set: SourceSet) -> None:
        for r in records:
            r.defined_in = r.module
            top, sep, rest = r.name.partition(".")
            alias = aliases.get((r.module, top))
            if alias is None:
                # not reachable from any public namespace: lives in a private module or is excluded by __all__
                r.exported, r.export_evidence = False, ""
                r.qualified_name = f"{r.module}.{r.name}"
                continue
            amod, aname, ev = alias
            ren = lambda s: aname + s[len(top):] if s == top or s.startswith(top + ".") else s
            r.module, r.name = amod, aname + (sep + rest if sep else "")
            r.parent, r.prerequisites = ren(r.parent) if r.parent else "", [ren(p) for p in r.prerequisites]
            r.exported, r.export_evidence = True, ev
            r.qualified_name = f"{amod}.{r.name}"
            if doc_set.url_template:
                try:
                    r.doc_url = doc_set.url_template.format(qualname=r.qualified_name, qualified=r.qualified_name,
                                                            module=amod, name=r.name, library=doc_set.library)
                except (KeyError, IndexError, ValueError):
                    pass
