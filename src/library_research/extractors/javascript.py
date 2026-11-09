"""JavaScript public API extraction. Public = exported.

Handles `export function/class/const`, `export { a, b }`, `export default name`, re-exports across files
(`export { a } from './x'`, `export * from './y'`), `module.exports = {...}` and `exports.name = ...`.
Re-exports from external packages are reported as unsupported, not followed.

Also public: static members assigned to an exported function/object (`dayjs.extend = (plugin) => {...}`),
and a class that an exported function returns (`return new Dayjs(cfg)`, export_evidence
"returned_by_export"). Private by convention: names starting with `_`, `#` or `$`, and one-letter names
(minified or internal helpers).
"""
from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable, Optional

from .treesitter import FileState, TreeSitterExtractor, node_text, squash, top_level

_FUNCS = {"arrow_function", "function_expression", "function", "generator_function"}


class JavaScriptExtractor(TreeSitterExtractor):
    language = "javascript"
    grammar = "tree_sitter_javascript"
    extensions = (".js", ".mjs", ".cjs")

    # ---- pass 1: re-exports across files ------------------------------------------------
    @staticmethod
    def _resolve(base: Path, spec: str) -> Optional[Path]:
        if not spec.startswith("."):
            return None
        target = (base.parent / spec).resolve()
        for cand in (target, *(Path(str(target) + e) for e in (".js", ".mjs", ".cjs")),
                     target / "index.js", target / "index.mjs"):
            if cand.is_file():
                return cand
        return None

    def prepare(self, parsed: list[tuple[Path, bytes, Any]]) -> dict:
        named: dict[Path, set[str]] = defaultdict(set)
        star: set[Path] = set()
        for path, _, tree in parsed:
            for child in top_level(tree.root_node):
                if child.type != "export_statement":
                    continue
                src = child.child_by_field_name("source")
                if src is None:
                    continue
                target = self._resolve(path, node_text(src).strip("'\"`"))
                if target is None:
                    self.coverage["unsupported_features"].append(
                        f"{path.name}: re-export from {node_text(src)} not resolved (external package or unknown path)")
                    continue
                clause = next((c for c in child.named_children if c.type == "export_clause"), None)
                if clause is None:
                    star.add(target)
                else:
                    named[target] |= {node_text(s.child_by_field_name("name")) for s in clause.named_children
                                      if s.child_by_field_name("name") is not None}
        return {"named": named, "star": star}

    # ---- pass 2: declarations ----------------------------------------------------------
    @staticmethod
    def _decls(node: Any) -> Iterable[tuple[str, str, Any]]:
        if node is None:
            return
        if node.type in ("function_declaration", "generator_function_declaration"):
            yield node_text(node.child_by_field_name("name")), "function", node
        elif node.type == "class_declaration":
            yield node_text(node.child_by_field_name("name")), "class", node
        elif node.type in ("lexical_declaration", "variable_declaration"):
            for d in node.named_children:
                val = d.child_by_field_name("value") if d.type == "variable_declarator" else None
                if val is not None and val.type in _FUNCS:
                    yield node_text(d.child_by_field_name("name")), "function", val
                elif val is not None and val.type == "class":
                    yield node_text(d.child_by_field_name("name")), "class", val

    @staticmethod
    def _params(item: Any) -> list[str]:
        plist = item.child_by_field_name("parameters")
        if plist is None:
            single = item.child_by_field_name("parameter")
            return [squash(node_text(single))] if single is not None else []
        return [squash(node_text(c)) for c in plist.named_children]

    @staticmethod
    def _private(name: str) -> bool:
        return not name or name.startswith(("_", "#", "$")) or len(name) < 2

    def _exports(self, root: Any, st: FileState) -> tuple[dict[str, tuple[str, Any, Any]], dict[str, str]]:
        top: dict[str, tuple[str, Any, Any]] = {}
        exported: dict[str, str] = {name: "export_statement"
                                    for name in st.extra.get("named", {}).get(st.path.resolve(), ())}
        statics: list[tuple[str, str, Any, Any]] = []
        st.extra.setdefault("statics", {})[st.path] = statics
        for child in top_level(root):
            node, is_exp = child, False
            if child.type == "export_statement":
                is_exp, node = True, child.child_by_field_name("declaration")
                if node is None:
                    if child.child_by_field_name("source") is None:
                        for c in child.named_children:
                            if c.type == "export_clause":
                                for s in c.named_children:
                                    if s.child_by_field_name("name") is not None:
                                        exported[node_text(s.child_by_field_name("name"))] = "export_statement"
                            elif c.type == "identifier":            # export default dayjs
                                exported[node_text(c)] = "export_statement"
                    continue
            for name, kind, item in self._decls(node):
                top.setdefault(name, (kind, item, child))
                if is_exp:
                    exported[name] = "export_statement"
            if node.type == "expression_statement" and node.named_children and \
                    node.named_children[0].type == "assignment_expression":
                e = node.named_children[0]
                self._commonjs(e, child, top, exported)
                sm = re.fullmatch(r"([A-Za-z_$][\w$]*)\.([A-Za-z_$][\w$]*)", node_text(e.child_by_field_name("left")))
                right = e.child_by_field_name("right")
                if sm and sm.group(1) not in ("module", "exports") and right is not None:
                    statics.append((sm.group(1), sm.group(2), right, child))   # dayjs.extend = (...) => {}
        if st.path.resolve() in st.extra.get("star", set()):
            for name in top:
                exported.setdefault(name, "export_statement")
        for name, (kind, item, _) in top.items():          # `return new Dayjs(cfg)` in an exported function
            if kind != "function" or name not in exported:
                continue
            for cls in re.findall(r"\bnew\s+([A-Za-z_$][\w$]*)\s*\(", node_text(item)):
                if cls in top and top[cls][0] == "class" and cls not in exported:
                    exported[cls] = "returned_by_export"
        return top, exported

    @staticmethod
    def _commonjs(e: Any, anchor: Any, top: dict, exported: dict) -> None:
        left, right = node_text(e.child_by_field_name("left")), e.child_by_field_name("right")
        m = re.fullmatch(r"(?:module\.)?exports\.(\w+)", left)
        if m and right is not None and right.type in _FUNCS:
            top.setdefault(m.group(1), ("function", right, anchor))
            exported[m.group(1)] = "export_statement"
        elif left == "module.exports" and right is not None:
            if right.type == "identifier":
                exported[node_text(right)] = "export_statement"
            for p in right.named_children if right.type == "object" else []:
                val = p.child_by_field_name("value") if p.type == "pair" else p
                if val is not None and val.type in ("identifier", "shorthand_property_identifier"):
                    exported[node_text(val)] = "export_statement"

    def extract_file(self, root: Any, st: FileState) -> None:
        top, exported = self._exports(root, st)
        for name, (kind, item, anchor) in top.items():
            if name not in exported or self._private(name):
                continue
            params = self._params(item) if kind == "function" else []
            self.add(st, "", name, kind, item, anchor,
                     signature=f"({', '.join(params)})" if kind == "function" else f"class {name}",
                     params=params, header=node_text(anchor)[:300], export_evidence=exported[name])
            body = item.child_by_field_name("body")
            for m in (body.named_children if kind == "class" and body is not None else []):
                mname = node_text(m.child_by_field_name("name"))
                if m.type != "method_definition" or self._private(mname):
                    continue
                mp = self._params(m)
                self.add(st, "", f"{name}.{mname}", "constructor" if mname == "constructor" else "method", m, m,
                         signature=f"{mname}({', '.join(mp)})", params=mp, parent=name,
                         header=node_text(m)[:200], export_evidence=exported[name])
        for obj, prop, right, anchor in st.extra.get("statics", {}).get(st.path, []):
            if obj not in exported or obj not in top or self._private(obj) or self._private(prop) \
                    or prop == "prototype":
                continue
            ref = top.get(node_text(right)) if right.type == "identifier" else None
            if ref is not None and ref[0] == "function":     # dayjs.locale = parseLocale
                right = ref[1]
            is_fn = right.type in _FUNCS or right.type in ("function_declaration", "generator_function_declaration")
            params = self._params(right) if is_fn else []
            self.add(st, "", f"{obj}.{prop}", "method" if is_fn else "property", right, anchor,
                     signature=f"{prop}({', '.join(params)})" if is_fn else f"{prop} = {squash(node_text(right))[:60]}",
                     params=params, parent=obj, header=node_text(anchor)[:200], export_evidence=exported[obj])
