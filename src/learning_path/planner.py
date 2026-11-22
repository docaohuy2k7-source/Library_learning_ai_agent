"""Các khối dùng chung của lộ trình học: ApiItem, LearnerProfile, Lesson, chọn/sắp xếp/chia thời gian.

Luồng MỚI (xem outline.py và course/):
  ApiItem (từ research) -> chọn & sắp xếp -> chia chương/bài -> CourseOutline (khung, cho MENTOR chỉnh sửa)
  ... người học bắt đầu một bài -> LessonWriter.write(...) sinh nội dung ĐÚNG bài đó.
File này không còn dựng cả khóa kèm nội dung một lần.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from graphlib import TopologicalSorter
from typing import Optional, Protocol


# ---------- 1. Cấu trúc dữ liệu (chốt schema này với cả nhóm) ----------

@dataclass
class ApiItem:                      # đầu vào, do nhóm 2 (Vọng) cung cấp
    name: str                       # vd "pandas.read_csv"
    summary: str
    topic: str                      # vd "Loading data"
    difficulty: int                 # 1 (dễ) .. 5 (khó)
    requires: list[str] = field(default_factory=list)  # tên API cần học trước
    essential: bool = True          # False = có thể bỏ khi thiếu thời gian
    source_url: str = ""


@dataclass
class LearnerProfile:
    library: str
    version: str
    level: str = "beginner"         # beginner | intermediate
    days: int = 14
    minutes_per_day: int = 60


@dataclass
class Lesson:
    id: str
    title: str
    api_names: list[str]
    minutes: int
    explanation: str = ""
    code_example: str = ""
    quiz: list[dict] = field(default_factory=list)       # mỗi câu có "level" 1-5, sắp dễ -> khó
    exercises: list[dict] = field(default_factory=list)  # bài tập coding, "level" 1-5, sắp dễ -> khó
    verified: bool = False          # nhóm 4 (sandbox) mới được đổi thành True
    sources: list[str] = field(default_factory=list)


# ---------- 2. Chọn API và sắp thứ tự theo phụ thuộc ----------

def select_items(items: list[ApiItem], profile: LearnerProfile,
                 budget_min: int, base_min_per_api: int = 20):
    """Bỏ bớt mục không thiết yếu / quá khó nếu vượt ngân sách. Trả (items, warnings)."""
    warnings: list[str] = []
    max_diff = 3 if profile.level == "beginner" else 5
    kept = [i for i in items if i.essential or i.difficulty <= max_diff]
    warnings += [f"Bỏ '{i.name}' vì quá khó cho trình độ {profile.level} (độ khó {i.difficulty})."
                 for i in items if i not in kept]                     # Transparency: không bỏ âm thầm
    # Nếu vẫn quá nhiều, bỏ dần mục không thiết yếu khó nhất
    rank = {id(i): n for n, i in enumerate(items)}                 # thứ tự từ research = độ quan trọng
    kept.sort(key=lambda i: (i.essential, -i.difficulty, -rank[id(i)]))
    while kept and len(kept) * base_min_per_api > budget_min and not kept[0].essential:
        dropped = kept.pop(0)
        warnings.append(f"Bỏ '{dropped.name}' do không đủ thời gian.")
    kept.sort(key=lambda i: rank[id(i)])
    if len(kept) * base_min_per_api > budget_min:
        warnings.append("Ngân sách thời gian quá thấp cho các mục thiết yếu; "
                        "cần tăng thời gian hoặc giảm phạm vi.")
    return kept, warnings


def order_items(items: list[ApiItem]) -> list[ApiItem]:
    """Topological sort: học API cần thiết trước; cùng cấp thì dễ trước, rồi theo thứ hạng."""
    by_name = {i.name: i for i in items}
    pos = {i.name: n for n, i in enumerate(items)}   # cùng độ khó: giữ thứ tự xếp hạng, không theo ABC
    ts = TopologicalSorter({i.name: [r for r in i.requires if r in by_name] for i in items})
    ts.prepare()
    ordered: list[ApiItem] = []
    while ts.is_active():
        ready = sorted(ts.get_ready(), key=lambda n: (by_name[n].difficulty, pos[n]))
        ordered += [by_name[n] for n in ready]
        ts.done(*ready)
    return ordered


# ---------- 3. Chia chương và bài học ----------

def build_chapters(ordered: list[ApiItem], apis_per_lesson: int = 2) -> list[list[list[ApiItem]]]:
    """Gom theo topic -> chương; mỗi chương chia thành các bài (nhóm vài API)."""
    topics: dict[str, list[ApiItem]] = {}
    for it in ordered:                       # dict giữ thứ tự xuất hiện đầu tiên
        topics.setdefault(it.topic, []).append(it)
    return [[grp[i:i + apis_per_lesson] for i in range(0, len(grp), apis_per_lesson)]
            for grp in topics.values()]


def allocate_minutes(group: list[ApiItem], pool_per_unit: float) -> int:
    weight = sum(1 + 0.25 * (i.difficulty - 1) for i in group)
    return max(10, round(weight * pool_per_unit))


# ---------- 4. Sinh nội dung (LLM) - cắm client thật vào đây ----------

class LessonWriter(Protocol):
    """Sinh nội dung MỘT bài. `extra` = ngữ cảnh theo người học/bài (mục tiêu, ghi chú mentor, điểm yếu...),
    `contexts` = căn cứ research theo tên API (course.api_context). Trả dict explanation/code_example/quiz/exercises."""
    def write(self, group: list[ApiItem], profile: LearnerProfile, extra: str = "",
              contexts: Optional[dict] = None) -> dict: ...


class MockWriter:
    """Dùng để test pipeline khi chưa có LLM. Luôn để verified=False."""
    source = "mock"

    def write(self, group, profile, extra="", contexts=None):
        return {
            "explanation": "TODO: " + "; ".join(g.summary for g in group),
            "code_example": "# TODO: LLM sinh code, nhóm 4 sẽ chạy kiểm chứng\n",
            "quiz": [{"q": f"{g.name} dùng để làm gì?", "answer": g.summary, "level": 1} for g in group],
            "exercises": [{"title": f"Thực hành {g.name}", "level": 1, "instructions": "TODO",
                           "starter_code": "# TODO\n", "solution": "", "hint": ""} for g in group[:1]],
        }


# Gợi ý prompt cho LLM thật: ép trả JSON, chỉ dùng tài liệu đã truy xuất.
LESSON_PROMPT = """Bạn viết bài học cho người {level} về thư viện {library} {version}.
Chỉ dùng thông tin trong TÀI LIỆU dưới đây, không bịa hàm/tham số.
API cần dạy: {apis}
TÀI LIỆU: {docs}
Trả về JSON: {{"explanation": str, "code_example": str, "quiz": [{{"q": str, "answer": str, "level": int}}], "exercises": [{{"title": str, "level": int, "instructions": str, "starter_code": str, "solution": str}}]}}"""
