"""Nhóm 3 - Xây dựng lộ trình học.

Luồng: ApiItem (từ nhóm 2) + LearnerProfile -> chọn & sắp xếp -> chia chương
-> chia thời gian -> sinh nội dung bài học (LLM) -> StudyPlan (JSON cho nhóm 1 và 4).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from graphlib import TopologicalSorter
from typing import Protocol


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


@dataclass
class Chapter:
    id: str
    title: str
    lessons: list[Lesson]

    @property
    def minutes(self) -> int:
        return sum(l.minutes for l in self.lessons)


@dataclass
class StudyPlan:
    library: str
    version: str
    chapters: list[Chapter]
    project_minutes: int
    warnings: list[str] = field(default_factory=list)  # ràng buộc Transparency

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)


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
    while len(kept) * base_min_per_api > budget_min and not kept[0].essential:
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
    def write(self, group: list[ApiItem], profile: LearnerProfile) -> dict: ...


class MockWriter:
    """Dùng để test pipeline khi chưa có LLM. Luôn để verified=False."""
    def write(self, group, profile):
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


# ---------- 5. Ráp thành StudyPlan ----------

def build_study_plan(items: list[ApiItem], profile: LearnerProfile,
                     writer: LessonWriter, project_ratio: float = 0.2) -> StudyPlan:
    total = profile.days * profile.minutes_per_day
    project_min = round(total * project_ratio)          # dành cho mini-project
    learn_budget = total - project_min

    kept, warnings = select_items(items, profile, learn_budget)
    chapters_groups = build_chapters(order_items(kept))

    units = sum(1 + 0.25 * (i.difficulty - 1) for ch in chapters_groups for g in ch for i in g)
    pool_per_unit = learn_budget / units if units else 0

    chapters: list[Chapter] = []
    for ci, ch in enumerate(chapters_groups, 1):
        lessons = []
        for li, group in enumerate(ch, 1):
            content = writer.write(group, profile)
            lessons.append(Lesson(
                id=f"C{ci}L{li}",
                title=" + ".join(g.name.split(".")[-1] for g in group),
                api_names=[g.name for g in group],
                minutes=allocate_minutes(group, pool_per_unit),
                sources=[g.source_url for g in group if g.source_url],
                **content,
            ))
        chapters.append(Chapter(id=f"C{ci}", title=ch[0][0].topic, lessons=lessons))

    plan = StudyPlan(profile.library, profile.version, chapters, project_min, warnings)
    check_coverage(plan, kept, warnings)
    return plan


def check_coverage(plan: StudyPlan, items: list[ApiItem], warnings: list[str]) -> None:
    """Mỗi API phải có >=1 bài học và >=1 câu quiz (Mục 4.2.2)."""
    for it in items:
        lessons = [l for c in plan.chapters for l in c.lessons if it.name in l.api_names]
        if not lessons:
            warnings.append(f"'{it.name}' chưa có bài học.")
        elif not any(l.quiz for l in lessons):
            warnings.append(f"'{it.name}' chưa có câu quiz.")
        elif not any(l.exercises for l in lessons):
            warnings.append(f"'{it.name}' chưa có bài tập coding.")


if __name__ == "__main__":
    demo = [
        ApiItem("pandas.read_csv", "Đọc file CSV thành DataFrame", "Loading data", 1, source_url="https://pandas.pydata.org/docs/"),
        ApiItem("pandas.DataFrame", "Bảng dữ liệu 2 chiều", "Core objects", 1),
        ApiItem("DataFrame.head", "Xem vài dòng đầu", "Core objects", 1, requires=["pandas.DataFrame"]),
        ApiItem("DataFrame.loc", "Chọn dòng/cột theo nhãn", "Selecting data", 2, requires=["pandas.DataFrame"]),
        ApiItem("DataFrame.groupby", "Gom nhóm và tổng hợp", "Aggregation", 3, requires=["DataFrame.loc"]),
        ApiItem("DataFrame.merge", "Nối hai bảng", "Combining data", 4, essential=False, requires=["pandas.DataFrame"]),
    ]
    prof = LearnerProfile("pandas", "2.2", "beginner", days=14, minutes_per_day=60)
    plan = build_study_plan(demo, prof, MockWriter())
    for c in plan.chapters:
        print(f"{c.id} {c.title} ({c.minutes}')")
        for l in c.lessons:
            print(f"   {l.id} {l.title} - {l.minutes}' - {l.api_names}")
    print("Mini-project:", plan.project_minutes, "phút | Cảnh báo:", plan.warnings)
