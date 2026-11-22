"""Adapter: research ApiRecord -> learning_path ApiItem (the contract between group 2 and group 3)."""
from __future__ import annotations

import re

from course.models import ApiContext
from learning_path import ApiItem

from .research_api import ApiRecord

DIFFICULTY_BY_STAGE = {"beginner": 1, "intermediate": 3, "advanced": 4}

# Internal / niche modules a learner should not start with
_INTERNAL = re.compile(r"(^|\.)_|\.core\.computation\.|\.core\.interchange\.|\.errors\.|\.tests?\.")


def is_user_facing(r: ApiRecord) -> bool:
    return not _INTERNAL.search(r.qualified_name)


def code_permalink(source, r: ApiRecord) -> str:
    """Link to the exact definition at the researched commit (evidence for the lesson)."""
    repo = (getattr(source, "repository_url", "") or "").removesuffix(".git").rstrip("/")
    commit = getattr(source, "commit", "")
    if "github.com" in repo and commit and r.source_path:
        return f"{repo}/blob/{commit}/{r.source_path}" + (f"#L{r.source_line}" if r.source_line else "")
    return ""


def to_api_items(records: list[ApiRecord], source=None) -> list[ApiItem]:
    qualified = {(r.module, r.name): r.qualified_name for r in records}
    items = []
    for r in records:
        diff = DIFFICULTY_BY_STAGE.get(r.stage, 3)
        if len(r.parameters) > 4:          # many parameters -> a bit harder
            diff = min(5, diff + 1)
        requires = [qualified[(r.module, p)] for p in r.prerequisites if (r.module, p) in qualified]
        official = next((e.source_url for e in r.evidence
                         if e.source_type == "official_docs" and e.source_url), "")
        items.append(ApiItem(
            name=r.qualified_name,
            summary=r.purpose or f"{r.kind} {r.name}",
            topic=r.parent or (r.name if r.kind == "class" else r.module),
            difficulty=diff,
            requires=requires,
            essential=r.importance >= 3,
            source_url=r.doc_url or official or code_permalink(source, r),
        ))
    return items


MAX_EXCERPTS, MAX_EXAMPLES, MAX_EXCERPT_CHARS = 4, 3, 600


def to_api_contexts(records: list[ApiRecord], source=None) -> dict[str, ApiContext]:
    """Căn cứ gọn cho từng API, lưu cùng khóa học ngay lúc mentor tạo lộ trình.
    Nhờ đó lúc người học mở bài, AI sinh nội dung từ đúng căn cứ này mà không phải research lại."""
    out: dict[str, ApiContext] = {}
    for r in records:
        seen, excerpts = set(), []
        for e in r.evidence:
            if e.excerpt and e.source_type != "declaration" and e.excerpt not in seen and len(excerpts) < MAX_EXCERPTS:
                seen.add(e.excerpt)
                excerpts.append({"source_type": e.source_type, "excerpt": e.excerpt[:MAX_EXCERPT_CHARS], "url": e.source_url})
        examples = [{"path": e.source_path, "line": e.line, "excerpt": e.excerpt[:MAX_EXCERPT_CHARS]}
                    for e in r.examples[:MAX_EXAMPLES] if e.excerpt]
        out[r.qualified_name] = ApiContext(
            name=r.qualified_name, kind=r.kind, signature=r.signature, excerpts=excerpts, examples=examples,
            source_url=r.doc_url or r.source_url or code_permalink(source, r))
    return out
