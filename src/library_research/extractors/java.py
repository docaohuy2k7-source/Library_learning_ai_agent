"""Java public API extraction. Public = `public` modifier, or a member of a public interface.

Package-private and private types/members are excluded; overloads stay distinct; constructors are
folded into their class; a class signature is the text before its body, never a method's parameters.
Inherited members are not expanded.
"""
from __future__ import annotations

from typing import Any

from .treesitter import FileState, TreeSitterExtractor, node_text, squash

_TYPES = {"class_declaration", "interface_declaration", "enum_declaration", "record_declaration",
          "annotation_type_declaration"}


class JavaExtractor(TreeSitterExtractor):
    language = "java"
    grammar = "tree_sitter_java"
    extensions = (".java",)

    def extract_file(self, root: Any, st: FileState) -> None:
        pkg = next((squash(node_text(c)).removeprefix("package").rstrip(";").strip()
                    for c in root.named_children if c.type == "package_declaration"), "")
        for c in root.named_children:
            self._type(c, pkg, [], False, st)

    @staticmethod
    def _modifiers(node: Any) -> str:
        return node_text(next((c for c in node.named_children if c.type == "modifiers"), None))

    def _type(self, node: Any, pkg: str, classes: list[str], in_interface: bool, st: FileState) -> None:
        if node.type not in _TYPES:
            return
        if "public" not in self._modifiers(node) and not in_interface:
            return
        name, body = node_text(node.child_by_field_name("name")), node.child_by_field_name("body")
        scoped = ".".join(classes + [name])
        header = self.header(st, node, body)
        self.add(st, pkg, scoped, "enum" if node.type == "enum_declaration" else "class", node, node,
                 signature=header[:200], parent=".".join(classes), header=header,
                 export_evidence="interface_member" if in_interface else "public_modifier")
        is_iface = node.type == "interface_declaration"
        for m in (body.named_children if body is not None else []):
            if m.type in _TYPES:
                self._type(m, pkg, classes + [name], is_iface, st)
            elif m.type in ("method_declaration", "constructor_declaration"):
                self._member(m, pkg, scoped, is_iface, st)

    def _member(self, m: Any, pkg: str, scoped: str, is_iface: bool, st: FileState) -> None:
        mods = self._modifiers(m)
        if "public" not in mods and not (is_iface and "private" not in mods):
            return
        name = node_text(m.child_by_field_name("name"))
        plist = m.child_by_field_name("parameters")
        params = [squash(node_text(c)) for c in (plist.named_children if plist is not None else [])]
        ret = node_text(m.child_by_field_name("type"))
        self.add(st, pkg, f"{scoped}.{name}", "constructor" if m.type == "constructor_declaration" else "method",
                 m, m, signature=squash(f"{ret} {name}({', '.join(params)})"), params=params, ret=ret,
                 parent=scoped, header=mods,
                 export_evidence="public_modifier" if "public" in mods else "interface_member")
