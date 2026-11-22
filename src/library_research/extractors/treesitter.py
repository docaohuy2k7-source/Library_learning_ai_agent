"""Shared machinery for tree-sitter based extractors (C/C++, JavaScript, Java).

Subclasses set `language`, `grammar`, `extensions` and implement `extract_file()`. Optional hooks:
`preprocess()` rewrites bytes before parsing (must keep byte offsets), `prepare()` runs a pass over
all parsed files (e.g. JavaScript re-exports). Install grammars with:
    pip install tree-sitter tree-sitter-cpp tree-sitter-javascript tree-sitter-java
"""
from __future__ import annotations

import importlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from . import comments as cmt
from .doccomments import tidy
from ..models import ApiRecord, SourceSet
from ..util import IGNORED_DIRS, iter_files
from .base import FunctionExtractor

DEPRECATED_RE = re.compile(
    r"\[\[\s*(?:\w+\s*::\s*)?deprecated|__attribute__\s*\(\(\s*deprecated|__declspec\s*\(\s*deprecated"
    r"|\b[A-Z][A-Z0-9_]*DEPRECATED\w*\b|[@\\]deprecated\b|@Deprecated\b")


def node_text(node: Any) -> str:
    return node.text.decode("utf-8", "replace") if node is not None else ""


def squash(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def leading_comment(anchor: Any) -> tuple[str, str]:
    """(first descriptive line, full raw text) of the comment block directly above `anchor`."""
    block, cur, prev = [], anchor, anchor.prev_sibling
    while prev is not None and prev.type in ("comment", "line_comment", "block_comment"):
        gap = cur.start_point[0] - prev.end_point[0]
        doc = node_text(prev).lstrip().startswith(("/**", "///", "//!", "/*!"))
        if gap > 1 and not (doc and gap <= 2 and cur is anchor):   # a doc comment may sit one blank line above
            break
        block.insert(0, node_text(prev))
        cur, prev = prev, prev.prev_sibling
    raw = "\n".join(block)
    cleaned = re.sub(r"(?m)^\s*(/\*+!?|\*+/|\*|///?!?|//+)\s?|\*+/\s*$", "", raw)
    for line in cleaned.splitlines():
        line = re.sub(r"^[@\\]brief\s*", "", line.strip())
        if line and not line.startswith(("@", "\\")):
            return line[:240], raw
    return "", raw


def top_level(node: Any) -> list[Any]:
    """Named children, with ERROR nodes flattened: when tree-sitter cannot match one construct (an #if inside
    a base-class list, a macro it cannot expand) it may wrap a whole include-guard block in ERROR, but the
    declarations inside are still well-formed nodes, so they are kept instead of losing the entire file."""
    out = []
    for c in node.named_children:
        if c.type == "ERROR":
            out += top_level(c)
        else:
            out.append(c)
    return out


def unparsed_bytes(node: Any) -> int:
    """Bytes inside ERROR nodes that no well-formed child covers (comments count as covered)."""
    if node.type != "ERROR":
        return sum(unparsed_bytes(c) for c in node.children) if node.has_error else 0
    lost = node.end_byte - node.start_byte
    for c in node.named_children:
        lost -= c.end_byte - c.start_byte
        lost += unparsed_bytes(c)
    return max(0, lost)


def make_parser(grammar_module: str):
    try:
        from tree_sitter import Language, Parser
        language = Language(importlib.import_module(grammar_module).language())
        try:
            return Parser(language)
        except TypeError:
            parser = Parser()
            parser.language = language
            return parser
    except (ImportError, AttributeError, TypeError) as exc:
        raise RuntimeError(f"Tree-sitter support missing. Install: pip install tree-sitter "
                           f"{grammar_module.replace('_', '-')}") from exc


@dataclass
class FileState:
    doc_set: SourceSet
    path: Path
    source: bytes                    # original bytes (parse input may have macros blanked)
    records: list[ApiRecord]
    seen: set
    export_evidence: str
    extra: dict = field(default_factory=dict)
    obsolete_depth: int = 0          # > 0 while inside an "obsolete/deprecated" preprocessor block
    pending: list = field(default_factory=list)   # declarations whose comment is chosen once the file is read


class TreeSitterExtractor(FunctionExtractor):
    grammar = ""
    extensions: tuple[str, ...] = ()
    fallback_extensions: tuple[str, ...] = ()
    extra_ignored: frozenset = frozenset()
    SKIP_FILE = re.compile(r"(_impl|-inl|_internal|_detail|\.min|\.test|\.spec)\.\w+$")
    MAX_FILE_BYTES = 2_000_000

    # ---- hooks --------------------------------------------------------------------
    def preprocess(self, loaded: list[tuple[Path, bytes]]) -> list[bytes]:
        return [data for _, data in loaded]

    def prepare(self, parsed: list[tuple[Path, bytes, Any]]) -> dict:
        return {}

    def default_export_evidence(self, used_fallback: bool) -> str:
        return ""

    def extract_file(self, root: Any, st: FileState) -> None:
        raise NotImplementedError

    # ---- driver -------------------------------------------------------------------
    def get_functions(self, doc_set: SourceSet) -> list[ApiRecord]:
        root = Path(doc_set.api_root or doc_set.source_root or "")
        if not root.is_dir():
            raise ValueError(f"{type(self).__name__} needs an existing api_root/source_root directory.")
        parser = make_parser(self.grammar)
        files, used_fallback = self._files(root)
        if used_fallback:
            self.coverage["unsupported_features"].append(
                "no headers found; extracted from implementation files, so the public surface is approximate")
        self.coverage["files_found"] = len(files)
        loaded: list[tuple[Path, bytes]] = []
        for path in files:
            try:
                data = path.read_bytes()
            except OSError as exc:
                self.coverage["files_failed"].append(f"{self.rel(doc_set, path)}: {type(exc).__name__}")
                continue
            if len(data) > self.MAX_FILE_BYTES:
                self.coverage["files_skipped_too_large"].append(self.rel(doc_set, path))
                continue
            loaded.append((path, data))
        parsed = []
        self.coverage.setdefault("bytes_parsed", 0)
        self.coverage.setdefault("bytes_unparsed", 0)
        for (path, data), parse_input in zip(loaded, self.preprocess(loaded)):
            tree = parser.parse(parse_input)
            self.coverage["files_parsed"] += 1
            self.coverage["bytes_parsed"] += len(parse_input)
            if tree.root_node.has_error:
                self.coverage["files_with_syntax_errors"].append(self.rel(doc_set, path))
                self.coverage["bytes_unparsed"] += unparsed_bytes(tree.root_node)
            parsed.append((path, data, tree))
        extra = self.prepare(parsed)
        records: list[ApiRecord] = []
        seen: set = set()
        for path, data, tree in parsed:
            st = FileState(doc_set, path, data, records, seen, self.default_export_evidence(used_fallback), extra)
            self.extract_file(tree.root_node, st)
            self.describe(tree.root_node, st)
        return self.fold_constructors(records)

    def _files(self, root: Path) -> tuple[list[Path], bool]:
        def collect(exts: tuple[str, ...]) -> list[Path]:
            return [p for p in iter_files(root, exts, ignore_dirs=IGNORED_DIRS | self.extra_ignored,
                                          skipped=self.coverage["symlinks_skipped"])
                    if not self.SKIP_FILE.search(p.name)]
        primary = collect(self.extensions)
        if primary or not self.fallback_extensions:
            return primary, False
        return collect(self.fallback_extensions), True

    # ---- helpers for subclasses ------------------------------------------------------
    @staticmethod
    def header(st: FileState, anchor: Any, body: Any) -> str:
        """Original source text of a declaration up to its body (macros and attributes included)."""
        end = body.start_byte if body is not None else min(anchor.end_byte, anchor.start_byte + 400)
        line_start = st.source.rfind(b"\n", 0, anchor.start_byte) + 1
        prefix = re.split(rb"[;{}]", st.source[line_start:anchor.start_byte])[-1]   # e.g. a blanked FOO_DEPRECATED
        text = prefix + st.source[anchor.start_byte:max(anchor.start_byte, end)]
        return squash(text.decode("utf-8", "replace"))

    def add(self, st: FileState, module: str, name: str, kind: str, node: Any, anchor: Any, *, signature: str = "",
            params: Optional[list[str]] = None, ret: str = "", parent: str = "", header: str = "",
            export_evidence: Optional[str] = None) -> None:
        """Record a declaration; its comment is chosen in describe(), once every declaration of the file is
        known (a comment may only describe one of them; see comments.py)."""
        key = (module, name, signature)
        if key in st.seen:
            return
        st.seen.add(key)
        ev = st.export_evidence if export_evidence is None else export_evidence
        rel = self.rel(st.doc_set, st.path)
        line = node.start_point[0] + 1
        exported = bool(ev)
        rec = self.build(
            st.doc_set, module, name, kind=kind, signature=signature, parameters=params or [], return_type=ret,
            parent=parent, prerequisites=[parent] if parent and kind != "constructor" else [],
            deprecated=bool(DEPRECATED_RE.search(header)) or st.obsolete_depth > 0,
            exported=exported, export_evidence=ev, source_path=rel, source_line=line,
            evidence=self.code_evidence(squash(signature or name)[:200], rel, line, "", "source_comment"),
            confidence=round(0.4 + (0.1 if exported else 0), 2))
        st.records.append(rec)
        start = min(anchor.start_point[0], node.start_point[0])
        end = max(anchor.end_point[0], node.end_point[0])
        body = node.child_by_field_name("body")
        if body is not None and body.end_point[0] > body.start_point[0]:
            # a definition: only a comment on its signature lines describes it (`struct X {  // comment`),
            # never one on its closing brace (`}  // namespace`, `}  // function`)
            rows: tuple[int, ...] = tuple(range(start, body.start_point[0] + 1))
        else:
            rows = (end,)
        st.pending.append(cmt.Pending(rec, start, end, min(anchor.start_byte, node.start_byte), rows, header))

    def describe(self, root: Any, st: FileState) -> None:
        cmt.assign(root, st.source, st.pending)
        for p in st.pending:
            r = p.record
            if not p.assigned:
                continue
            purpose = tidy(cmt.purpose_line(p.assigned))
            r.purpose, r.purpose_origin = purpose, "source_comment" if purpose else ""
            r.doc = cmt.clean(p.assigned)[:2500]
            r.doc_confidence = p.score
            r.deprecated = r.deprecated or bool(DEPRECATED_RE.search(p.assigned))
            r.confidence = round(r.confidence + (0.15 if purpose else 0), 2)
            if purpose:
                r.evidence += self.code_evidence("", r.source_path, r.source_line, purpose, "source_comment")[1:]
        st.pending = []
