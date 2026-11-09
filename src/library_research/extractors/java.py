"""Java public API extraction. Public = `public` modifier, or a member of a public interface.

Package-private and private types/members are excluded; overloads stay distinct; constructors are
folded into their class; a class signature is the text before its body, never a method's parameters.
Inherited members are not expanded.

Packages with an `internal` or `impl` segment (com.google.gson.internal) are not public API by convention:
their types are extracted with exported=False. Overrides of java.lang.Object methods (toString, equals,
hashCode) are kind="protocol"; classes named *Exception/*Error that extend another class are kind="exception".
"""
from __future__ import annotations

from typing import Any

from .treesitter import FileState, TreeSitterExtractor, node_text, squash, top_level

_TYPES = {"class_declaration", "interface_declaration", "enum_declaration", "record_declaration",
          "annotation_type_declaration"}
INTERNAL_PACKAGE_PARTS = {"internal", "impl"}
OBJECT_METHODS = {"toString", "equals", "hashCode", "clone", "finalize", "compareTo"}


class JavaExtractor(TreeSitterExtractor):
    language = "java"
    grammar = "tree_sitter_java"
    extensions = (".java",)

    def extract_file(self, root: Any, st: FileState) -> None:
        pkg = next((squash(node_text(c)).removeprefix("package").rstrip(";").strip()
                    for c in top_level(root) if c.type == "package_declaration"), "")
        internal = bool(set(pkg.lower().split(".")) & INTERNAL_PACKAGE_PARTS)
        for c in top_level(root):
            self._type(c, pkg, [], False, st, internal)

    @staticmethod
    def _modifiers(node: Any) -> str:
        return node_text(next((c for c in node.named_children if c.type == "modifiers"), None))

    def _type(self, node: Any, pkg: str, classes: list[str], in_interface: bool, st: FileState,
              internal: bool = False) -> None:
        if node.type not in _TYPES:
            return
        if "public" not in self._modifiers(node) and not in_interface:
            return
        name, body = node_text(node.child_by_field_name("name")), node.child_by_field_name("body")
        scoped = ".".join(classes + [name])
        header = self.header(st, node, body)
        kind = "enum" if node.type == "enum_declaration" else "class"
        if kind == "class" and name.endswith(("Exception", "Error")) and \
                node.child_by_field_name("superclass") is not None:
            kind = "exception"
        self.add(st, pkg, scoped, kind, node, node,
                 signature=header[:200], parent=".".join(classes), header=header,
                 export_evidence="" if internal else "interface_member" if in_interface else "public_modifier")
        is_iface = node.type == "interface_declaration"
        for m in (body.named_children if body is not None else []):
            if m.type in _TYPES:
                self._type(m, pkg, classes + [name], is_iface, st, internal)
            elif m.type in ("method_declaration", "constructor_declaration"):
                self._member(m, pkg, scoped, is_iface, st, internal)

    def _member(self, m: Any, pkg: str, scoped: str, is_iface: bool, st: FileState, internal: bool = False) -> None:
        mods = self._modifiers(m)
        if "public" not in mods and not (is_iface and "private" not in mods):
            return
        name = node_text(m.child_by_field_name("name"))
        plist = m.child_by_field_name("parameters")
        params = [squash(node_text(c)) for c in (plist.named_children if plist is not None else [])]
        ret = node_text(m.child_by_field_name("type"))
        kind = "constructor" if m.type == "constructor_declaration" else \
            "protocol" if name in OBJECT_METHODS else "method"
        self.add(st, pkg, f"{scoped}.{name}", kind,
                 m, m, signature=squash(f"{ret} {name}({', '.join(params)})"), params=params, ret=ret,
                 parent=scoped, header=mods,
                 export_evidence="" if internal else "public_modifier" if "public" in mods else "interface_member")
