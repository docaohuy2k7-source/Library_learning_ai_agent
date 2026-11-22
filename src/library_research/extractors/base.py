"""Common extractor interface and record-building helpers."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..models import ApiRecord, Evidence, SourceSet
from ..util import SEP, short_name


def new_coverage() -> dict[str, Any]:
    return {"files_found": 0, "files_parsed": 0, "files_failed": [], "files_with_syntax_errors": [],
            "files_skipped_too_large": [], "symlinks_skipped": [], "unsupported_features": []}


class FunctionExtractor:
    """Turn a source tree into ApiRecords. Subclasses implement get_functions()."""
    language = ""

    def __init__(self) -> None:
        self.coverage = new_coverage()

    def get_functions(self, doc_set: SourceSet) -> list[ApiRecord]:
        raise NotImplementedError

    @staticmethod
    def build(doc_set: SourceSet, module: str, name: str, **kw: Any) -> ApiRecord:
        if not module and doc_set.language == "cpp":
            qualified = name              # global namespace: there is no "library::" scope in C++
        else:
            module = module or doc_set.library
            qualified = f"{module}{SEP.get(doc_set.language, '.')}{name}"
        url = ""
        if doc_set.url_template:
            try:
                url = doc_set.url_template.format(qualname=qualified, qualified=qualified, module=module,
                                                  name=name, library=doc_set.library)
            except (KeyError, IndexError, ValueError):
                url = ""
        return ApiRecord(module=module, name=name, qualified_name=qualified, doc_url=url, **kw)

    @staticmethod
    def rel(doc_set: SourceSet, path: Path) -> str:
        """Path relative to the repository root (falls back to the API root, then the file name)."""
        for base in (doc_set.source_root, doc_set.api_root):
            if base:
                try:
                    return path.resolve().relative_to(Path(base).resolve()).as_posix()
                except ValueError:
                    continue
        return path.name

    @staticmethod
    def code_evidence(decl: str, rel: str, line: int, purpose: str, origin: str) -> list[Evidence]:
        ev = [Evidence("declaration", excerpt=decl, source_path=rel, line=line)]
        if purpose:
            ev.append(Evidence(origin, excerpt=purpose, source_path=rel, line=line))
        return ev

    @staticmethod
    def fold_constructors(records: list[ApiRecord]) -> list[ApiRecord]:
        """Attach constructor signatures to their class; drop copy/move constructors."""
        classes = {(r.module, r.name): r for r in records if r.kind in ("class", "exception")}
        out = []
        for r in records:
            if r.kind != "constructor":
                out.append(r)
                continue
            cls = classes.get((r.module, r.parent))
            if cls is None:
                continue
            own = short_name(r.parent)
            if len(r.parameters) == 1 and re.search(rf"\b{re.escape(own)}\s*(&&|&)", r.parameters[0]):
                continue
            if len(cls.constructors) < 5 and r.signature not in cls.constructors:
                cls.constructors.append(r.signature)
            if not cls.parameters or len(r.parameters) < len(cls.parameters):
                cls.parameters = r.parameters
            cls.evidence.extend(e for e in r.evidence[:1] if e not in cls.evidence)
            if not cls.purpose and r.purpose and not re.match(
                    r"(?i)(constructs|creates|initiali[sz]es|instantiates|default|copy|move)\b", r.purpose):
                cls.purpose, cls.purpose_origin = r.purpose, r.purpose_origin   # "Constructs ..." is not the class
        return out
