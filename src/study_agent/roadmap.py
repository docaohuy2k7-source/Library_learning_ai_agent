"""AI tạo lộ trình cho MENTOR: research thư viện -> đề xuất outline (chưa có nội dung bài).

Đầu vào lấy từ những gì mentor đã cung cấp: link repo, tài liệu, tutorial, API của mini-project.
Đầu ra là `CourseOutline` để mentor xem và chỉnh sửa; không sinh nội dung bài ở bước này.
"""
from __future__ import annotations

import re
import urllib.parse
from datetime import datetime, timezone

from course.models import Course
from learning_path import CourseOutline, build_outline
from learning_path.outline import default_objectives

from .adapter import is_user_facing, to_api_contexts, to_api_items
from .fit_client import ApiError, FitClient
from .research_api import LibraryResearcher, ResearchResult
from .writer import parse_json_reply

_GH = re.compile(r"^https?://github\.com/([\w.\-]+)/([\w.\-]+?)(?:\.git)?/?$")

ENRICH_PROMPT = """Bạn là người thiết kế khóa học về thư viện {library} {version} cho người {level}.
Dưới đây là khung lộ trình do hệ thống đề xuất. Hãy đặt tên chương/bài rõ ràng bằng tiếng Việt (giữ nguyên tên hàm/lớp
bằng tiếng Anh) và viết 2-3 mục tiêu học tập ngắn cho mỗi bài. KHÔNG thêm/bớt/đổi thứ tự bài, KHÔNG nhắc API ngoài danh sách.
KHUNG: {outline}
Chỉ trả về JSON: {{"chapters": [{{"id": str, "title": str, "lessons": [{{"id": str, "title": str, "objectives": [str]}}]}}]}}"""


def github_repo(link: str) -> str:
    """'https://github.com/o/r' -> 'o/r'; 'o/r' giữ nguyên; khác -> ''."""
    link = (link or "").strip()
    m = _GH.match(link)
    if m:
        return f"{m.group(1)}/{m.group(2)}"
    return link if re.fullmatch(r"[\w.\-]+/[\w.\-]+", link) else ""


class RoadmapGenerator:
    def __init__(self, client: FitClient | None = None, researcher: LibraryResearcher | None = None):
        self.client = client                    # None => bỏ bước viết lại tên/mục tiêu bằng LLM
        self.researcher = researcher or LibraryResearcher()

    # -- bước 1: research theo tài liệu mentor đưa
    def research(self, course: Course, limit: int) -> ResearchResult:
        repo = github_repo(course.repository) or next(
            (github_repo(m.url) for m in course.materials if m.kind == "repo" and github_repo(m.url)), "")
        docs = tuple(course.material_urls("doc"))
        tutorials = tuple(course.material_urls("tutorial"))
        hosts = tuple({urllib.parse.urlparse(u).hostname for u in docs if urllib.parse.urlparse(u).hostname})
        return self.researcher.research(
            course.library, course.language, version=course.version, limit=limit, repository=repo or None,
            official_doc_urls=docs, tutorial_urls=tutorials, trusted_doc_hosts=hosts,   # mentor chịu trách nhiệm về nguồn họ đưa
            include=tuple(course.mini_project.allowed_apis))

    # -- bước 2: đề xuất lộ trình
    def generate(self, course: Course, result: ResearchResult | None = None) -> CourseOutline:
        budget_apis = max(5, int(course.target_minutes * 0.8 / 20))
        result = result or self.research(course, limit=budget_apis * 4)
        pinned = set(course.mini_project.allowed_apis)

        ranked = [r for r in result.records if is_user_facing(r)]
        chosen = ranked[:budget_apis] + [r for r in ranked[budget_apis:] if r.qualified_name in pinned]
        found = {r.qualified_name for r in chosen}

        items = to_api_items(chosen, result.source)
        outline = build_outline(items, course.level, course.target_minutes, pinned=pinned & found)
        outline.warnings = [f"Research: {result.status} (revision {result.source.revision or 'n/a'})"] + outline.warnings
        outline.warnings += [f"API '{a}' của mini-project không tìm thấy trong research; hãy kiểm tra tên hoặc thêm bài thủ công."
                             for a in sorted(pinned - found)]
        outline.warnings += [f"[{l.severity}] {l.code}: {l.message}" for l in result.limitations if l.severity in ("error", "warning")]

        course.api_items = items
        course.api_context = to_api_contexts(chosen, result.source)
        course.research_notes = list(outline.warnings)
        outline.project_minutes = course.mini_project.estimated_minutes or outline.project_minutes
        if self.client:
            self._enrich(course, outline)
        course.outline = outline
        course.updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return outline

    # -- bước 3 (tùy chọn): LLM đặt tên và mục tiêu; kết quả phải qua kiểm tra, sai thì giữ bản thuật toán
    def _enrich(self, course: Course, outline: CourseOutline) -> None:
        by_name = {i.name: i for i in course.api_items}
        skeleton = [{"id": c.id, "title": c.title,
                     "lessons": [{"id": l.id, "title": l.title,
                                  "apis": [{"name": a, "summary": by_name[a].summary if a in by_name else ""} for a in l.api_names]}
                                 for l in c.lessons]} for c in outline.chapters]
        import json
        prompt = ENRICH_PROMPT.format(library=course.library, version=course.version, level=course.level,
                                      outline=json.dumps(skeleton, ensure_ascii=False))
        try:
            data = parse_json_reply(self.client.chat(prompt))
            applied = apply_enrichment(outline, data)
        except (ApiError, ValueError, KeyError, TypeError) as e:
            outline.warnings.append(f"LLM không đặt được tên/mục tiêu, giữ bản mặc định: {str(e)[:120]}")
            return
        if not applied:
            outline.warnings.append("LLM trả về không khớp khung lộ trình, giữ bản mặc định.")


def apply_enrichment(outline: CourseOutline, data: dict) -> int:
    """Chỉ nhận title/objectives cho id ĐÃ CÓ; bỏ qua mọi thứ khác. Trả về số bài được cập nhật."""
    n = 0
    chapters = {c.id: c for c in outline.chapters}
    lessons = {l.id: l for l in outline.all_lessons()}
    for ch in data.get("chapters", []):
        c = chapters.get(ch.get("id"))
        if c and isinstance(ch.get("title"), str) and ch["title"].strip():
            c.title = ch["title"].strip()[:120]
        for ls in ch.get("lessons", []):
            l = lessons.get(ls.get("id"))
            if l is None:
                continue
            if isinstance(ls.get("title"), str) and ls["title"].strip():
                l.title = ls["title"].strip()[:120]
            obj = [o.strip() for o in ls.get("objectives", []) if isinstance(o, str) and o.strip()][:4]
            if obj:
                l.objectives = obj
            n += 1
    return n
