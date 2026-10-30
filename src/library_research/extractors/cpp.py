"""C/C++ public API extraction from headers.

Public = declared in a header, with public access, outside detail/internal namespaces, not `= delete`.

Most real C/C++ libraries put an export macro in front of every declaration (`IMGUI_API bool Begin(...)`,
`FMT_API`, `CURL_EXTERN`, `IM_FMTARGS(1)` after a parameter list). tree-sitter does not run the
preprocessor, so before parsing we blank those macros out with spaces:
* macros #defined in the scanned headers whose every definition is empty or attribute-like
  (`__declspec(...)`, `__attribute__((...))`, `[[...]]`, `extern "C"`, other such macros)
* undefined names that look like export macros (`FOO_API`, `FOO_EXPORT`, `FOO_EXTERN`, ...),
  e.g. from a CMake-generated export header that is not in the repository.
Blanking keeps byte offsets, so line numbers stay exact; deprecation is read from the original text.
Declarations inside #if/#ifdef blocks are visited; `#ifndef ..._OBSOLETE_...` blocks mark their
contents deprecated (and their #else branch not).
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable, Iterator

from .treesitter import FileState, TreeSitterExtractor, node_text, squash

CPP_HIDDEN = {"detail", "details", "internal", "impl", "private"}
EXPORT_SUFFIX_RE = re.compile(r"^[A-Z][A-Z0-9_]*_(?:API|EXPORT|EXPORTS|EXPORTED|EXTERN|DLL|DLLEXPORT|PUBLIC|"
                              r"VISIBLE|DECL|DECLSPEC)$")
_ATTR_WORDS = {"extern", "inline", "static", "constexpr", "__forceinline", "__inline", "noexcept", "__cdecl",
               "__stdcall"}
_ATTR_CALLS = {"__declspec", "__attribute__", "__pragma", "_Pragma"}
_WORD = re.compile(r"[A-Za-z_]\w*")
_IDENT_B = re.compile(rb"(?<![\w])[A-Za-z_]\w*")
_DEFINE = re.compile(r"\s*#\s*define\s+([A-Za-z_]\w*)(\([^)]*\))?(.*)$")


# --------------------------------------------------------------------------- macro handling
def _close_paren(s, i: int) -> int:
    """Index just after the ')' matching the '(' at s[i], or -1. Works on str and bytes."""
    depth = 0
    open_, close = ("(", ")") if isinstance(s, str) else (ord("("), ord(")"))
    for j in range(i, len(s)):
        if s[j] == open_:
            depth += 1
        elif s[j] == close:
            depth -= 1
            if depth == 0:
                return j + 1
    return -1


def _defines(text: str) -> Iterator[tuple[str, bool, str]]:
    """Yield (name, is_function_like, body) for every #define, joining continuation lines."""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        while line.endswith("\\") and i + 1 < len(lines):
            i += 1
            line = line[:-1] + " " + lines[i]
        i += 1
        m = _DEFINE.match(line)
        if m:
            body = re.sub(r"/\*.*?\*/|//.*$", "", m.group(3)).strip()
            yield m.group(1), m.group(2) is not None, body


def _attribute_only(body: str, obj: set[str], fn: set[str]) -> bool:
    """True if a macro body is empty or only attributes / storage keywords / other attribute macros."""
    i, n = 0, len(body)
    while True:
        while i < n and body[i].isspace():
            i += 1
        if i >= n:
            return True
        if body.startswith("[[", i):
            j = body.find("]]", i)
            if j < 0:
                return False
            i = j + 2
            continue
        if body.startswith('"C++"', i) or body.startswith('"C"', i):
            i += 5 if body.startswith('"C++"', i) else 3
            continue
        m = _WORD.match(body, i)
        if not m:
            return False
        word, i = m.group(), m.end()
        if word in _ATTR_WORDS or word in obj:
            continue
        if word in _ATTR_CALLS or word in fn:
            while i < n and body[i].isspace():
                i += 1
            if i < n and body[i] == "(":
                j = _close_paren(body, i)
                if j < 0:
                    return False
                i = j
                continue
        return False


def collect_attribute_macros(texts: Iterable[str]) -> tuple[set[str], set[str], set[str]]:
    """Return (object_like, function_like, real) macro names.

    A name is an attribute macro only if *every* definition of it is attribute-only, so a macro that
    expands to a real type in some configuration is never removed. `real` lists the rest.
    """
    by_name: dict[str, list[tuple[bool, str]]] = {}
    for text in texts:
        for name, func, body in _defines(text):
            by_name.setdefault(name, []).append((func, body))
    obj: set[str] = set()
    fn: set[str] = set()
    for _ in range(4):   # fixpoint: FMT_API -> FMT_VISIBILITY("default") -> __attribute__((...))
        changed = False
        for name, defs in by_name.items():
            if name in obj or name in fn:
                continue
            if all(_attribute_only(body, obj, fn) for _, body in defs):
                (fn if all(func for func, _ in defs) else obj).add(name)
                changed = True
        if not changed:
            break
    return obj, fn, set(by_name) - obj - fn


def blank_macros(data: bytes, obj: set[str], fn: set[str], real: set[str] = frozenset()) -> bytes:
    """Replace attribute-macro uses with spaces (same length), skipping preprocessor lines."""
    out = bytearray(data)
    offset = 0
    for line in data.split(b"\n"):
        if not line.lstrip().startswith(b"#"):
            pos = 0
            for m in _IDENT_B.finditer(line):
                s, e = m.span()
                if s < pos:
                    continue
                name = m.group().decode("ascii", "ignore")
                j = e
                while j < len(line) and line[j] in b" \t":
                    j += 1
                call = j < len(line) and line[j] == ord("(")
                if name in fn and call:
                    k = _close_paren(line, j)
                    if k > 0:
                        out[offset + s: offset + k] = b" " * (k - s)
                        pos = k
                elif not call and (name in obj or (name not in real and EXPORT_SUFFIX_RE.match(name))):
                    out[offset + s: offset + e] = b" " * (e - s)
                    pos = e
        offset += len(line) + 1
    return bytes(out)


# --------------------------------------------------------------------------- extractor
class CppExtractor(TreeSitterExtractor):
    language = "cpp"
    grammar = "tree_sitter_cpp"
    extensions = (".h", ".hpp", ".hh", ".hxx", ".h++")
    fallback_extensions = (".cpp", ".cc", ".cxx", ".c++")
    extra_ignored = frozenset({"detail", "internal", "impl"})
    PREPROC_BLOCKS = {"preproc_if", "preproc_ifdef", "preproc_else", "preproc_elif", "preproc_elifdef"}
    PREPROC_ELSE = {"preproc_else", "preproc_elif", "preproc_elifdef"}
    OBSOLETE_RE = re.compile(r"OBSOLETE|DEPRECATED|LEGACY", re.I)

    def preprocess(self, loaded: list[tuple[Path, bytes]]) -> list[bytes]:
        obj, fn, real = collect_attribute_macros(d.decode("utf-8", "replace") for _, d in loaded)
        self.coverage["macros_blanked"] = sorted(obj | fn)[:100]
        return [blank_macros(d, obj, fn, real) for _, d in loaded]

    def default_export_evidence(self, used_fallback: bool) -> str:
        return "source_fallback" if used_fallback else "header"

    def extract_file(self, root: Any, st: FileState) -> None:
        self._block(root, [], [], "public", st)

    # ---- traversal -------------------------------------------------------------------
    def _block(self, block: Any, ns: list[str], classes: list[str], access: str, st: FileState,
               obsolete_guard: bool = False) -> str:
        for child in block.named_children:
            t = child.type
            if t == "access_specifier":
                access = node_text(child).strip().rstrip(":").strip()
            elif t in self.PREPROC_BLOCKS:
                if t in self.PREPROC_ELSE and obsolete_guard:     # other branch of `#ifndef ..._OBSOLETE_...`
                    st.obsolete_depth -= 1
                    access = self._block(child, ns, classes, access, st)
                    st.obsolete_depth += 1
                    continue
                guard = t not in self.PREPROC_ELSE and self._is_obsolete_guard(child)
                st.obsolete_depth += guard
                access = self._block(child, ns, classes, access, st, obsolete_guard=guard)
                st.obsolete_depth -= guard
            else:
                self._item(child, child, ns, classes, access, "", st)
        return access

    def _is_obsolete_guard(self, node: Any) -> bool:
        head = node_text(node).split("\n", 1)[0]
        if not self.OBSOLETE_RE.search(head):
            return False
        return bool(re.match(r"\s*#\s*ifndef\b", head) or re.search(r"!\s*defined", head))

    def _item(self, node: Any, anchor: Any, ns: list[str], classes: list[str], access: str,
              tmpl: str, st: FileState) -> None:
        t = node.type
        if t == "template_declaration":
            params = next((c for c in node.named_children if c.type == "template_parameter_list"), None)
            inner = [c for c in node.named_children if c.type not in ("template_parameter_list", "requires_clause")]
            if inner:
                self._item(inner[-1], node, ns, classes, access, squash("template" + node_text(params)), st)
        elif t == "namespace_definition":
            name, body = node_text(node.child_by_field_name("name")), node.child_by_field_name("body")
            parts = name.split("::") if name else []
            if body is not None and parts and not any(p in CPP_HIDDEN or p.startswith("_") for p in parts):
                self._block(body, ns + parts, classes, "public", st)
        elif t == "linkage_specification":
            body = node.child_by_field_name("body")
            if body is not None and body.type == "declaration_list":
                self._block(body, ns, classes, access, st)
            elif body is not None:
                self._item(body, body, ns, classes, access, tmpl, st)
        elif t in ("class_specifier", "struct_specifier", "union_specifier"):
            self._class(node, anchor, ns, classes, access, tmpl, st)
        elif t == "enum_specifier":
            self._enum(node, anchor, ns, classes, access, st)
        elif t in ("function_definition", "declaration", "field_declaration"):
            self._function(node, anchor, ns, classes, access, tmpl, st)

    def _class(self, node: Any, anchor: Any, ns: list[str], classes: list[str], access: str,
               tmpl: str, st: FileState) -> None:
        name_node, body = node.child_by_field_name("name"), node.child_by_field_name("body")
        if name_node is None or body is None or (classes and access != "public"):
            return   # forward declaration, anonymous type, or non-public nested type
        name = squash(node_text(name_node))
        if "<" in name or name.startswith("_") or name in CPP_HIDDEN:
            return   # specialisations and internals
        bases = next((squash(node_text(c)) for c in node.named_children if c.type == "base_class_clause"), "")
        kw = node.type.split("_")[0]
        self.add(st, "::".join(ns), "::".join(classes + [name]), "class", node, anchor,
                 signature=squash(f"{tmpl} {kw} {name} {bases}"), parent="::".join(classes),
                 header=self.header(st, anchor, body))
        self._block(body, ns, classes + [name], "private" if node.type == "class_specifier" else "public", st)

    def _enum(self, node: Any, anchor: Any, ns: list[str], classes: list[str], access: str, st: FileState) -> None:
        name_node, body = node.child_by_field_name("name"), node.child_by_field_name("body")
        if name_node is None or body is None or (classes and access != "public"):
            return
        header = self.header(st, anchor, body)
        self.add(st, "::".join(ns), "::".join(classes + [squash(node_text(name_node))]), "enum", node, anchor,
                 signature=header[:200], parent="::".join(classes), header=header)

    def _function(self, node: Any, anchor: Any, ns: list[str], classes: list[str], access: str,
                  tmpl: str, st: FileState) -> None:
        typ = node.child_by_field_name("type")
        if typ is not None and typ.type in ("class_specifier", "struct_specifier", "union_specifier", "enum_specifier") \
                and typ.child_by_field_name("body") is not None:
            self._item(typ, typ, ns, classes, access, tmpl, st)   # type defined inside a declaration
        if classes and access != "public":
            return
        if re.match(r"\s*(friend|using|typedef|static_assert)\b", node_text(node)):
            return
        body = node.child_by_field_name("body")
        if body is not None and body.type == "delete_method_clause":
            return
        header = self.header(st, anchor, body)
        if re.search(r"=\s*delete\s*;?\s*$", header):
            return
        for d in node.children_by_field_name("declarator"):
            fd = self._func_declarator(d)
            inner = fd.child_by_field_name("declarator") if fd is not None else None
            if inner is None or inner.type not in ("identifier", "field_identifier"):
                continue   # not a function, or a destructor / operator / out-of-line definition
            name = node_text(inner)
            if name.startswith("_") or name in CPP_HIDDEN:
                continue
            is_ctor = bool(classes) and typ is None and name == classes[-1]
            kind = "constructor" if is_ctor else "method" if classes else "function"
            base = self._return_base(node, typ, d)
            dtext = squash(node_text(d))                  # declarator text already starts with any * or &
            lead = re.match(r"[*&\s]+", dtext)
            ret = base + (lead.group().replace(" ", "") if lead and base else "")
            trailing = next((c for c in fd.named_children if c.type == "trailing_return_type"), None)
            if trailing is not None and base == "auto":
                ret = squash(node_text(trailing)).lstrip("-> ")
            rest = dtext[lead.end():] if lead else dtext
            sig = f"{tmpl} {ret if base and base != 'auto' else base} {rest}"
            self.add(st, "::".join(ns), "::".join(classes + [name]), kind, node, anchor,
                     signature=squash(sig)[:300], params=self._params(fd), ret=ret,
                     parent="::".join(classes), header=header)

    @staticmethod
    def _return_base(node: Any, typ: Any, declarator: Any) -> str:
        """Return type including qualifiers that tree-sitter keeps as siblings (`const char`, `char const`)."""
        if typ is None:
            return ""
        parts = [c for c in node.children if c.end_byte <= declarator.start_byte
                 and (c.type == "type_qualifier" or (c.start_byte == typ.start_byte and c.type == typ.type))]
        return squash(" ".join(node_text(c) for c in parts)) or node_text(typ)

    @staticmethod
    def _func_declarator(d: Any) -> Any:
        while d is not None:
            if d.type == "function_declarator":
                return d
            if d.type in ("pointer_declarator", "reference_declarator", "parenthesized_declarator",
                          "attributed_declarator"):
                d = d.child_by_field_name("declarator") or next(
                    (c for c in d.named_children if c.type.endswith("declarator")), None)
            else:
                return None
        return None

    @staticmethod
    def _params(fd: Any) -> list[str]:
        plist = fd.child_by_field_name("parameters")
        out = []
        for c in (plist.children if plist is not None else []):
            if c.type in ("parameter_declaration", "optional_parameter_declaration", "variadic_parameter_declaration"):
                s = squash(node_text(c))
                if s != "void":
                    out.append(s)
            elif c.type == "...":          # C-style variadic: an unnamed token in tree-sitter
                out.append("...")
        return out
