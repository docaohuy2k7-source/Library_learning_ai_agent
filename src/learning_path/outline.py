"""Lộ trình (outline) của một khóa học: chỉ có KHUNG, chưa có nội dung bài.

* `build_outline`  : AI/thuật toán đề xuất lộ trình từ danh sách API đã research (cho mentor).
* `OutlineEditor`  : mentor chỉnh sửa (đổi tên, đổi thời lượng, thêm/xóa/di chuyển bài, chương).
* `validate_outline`: kiểm tra lộ trình (thứ tự phụ thuộc, phủ API của mini-project...).

Nội dung bài (lý thuyết, bài tập, quiz) KHÔNG nằm ở đây: nó được sinh khi người học bắt đầu bài đó
(xem course/lesson_gen.py).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Iterable, Optional

from .planner import (ApiItem, LearnerProfile, allocate_minutes, build_chapters, order_items,
                      select_items)

MIN_LESSON_MINUTES = 5
MAX_AI_LESSON_MINUTES = 90        # AI không đề xuất bài dài hơn mức này, dù ngân sách còn dư


class OutlineError(ValueError):
    """Thao tác chỉnh sửa không hợp lệ (id không tồn tại, vị trí sai...)."""


# ---------- 1. Cấu trúc dữ liệu ----------

@dataclass
class LessonOutline:
    id: str                                   # ổn định khi mentor đổi thứ tự (L1, L2...)
    title: str
    api_names: list[str] = field(default_factory=list)
    minutes: int = 20
    objectives: list[str] = field(default_factory=list)   # mục tiêu học tập, người học sẽ thấy
    notes: str = ""                           # ghi chú của mentor cho AI khi sinh bài ("nhấn mạnh lỗi X")
    essential: bool = True
    origin: str = "ai"                        # ai | mentor (mentor tạo hoặc đã sửa)
    # Bài thêm SAU khi khóa đã xuất bản (cập nhật khóa học). Bài gốc có các trường này rỗng.
    tag: str = ""                             # nhãn mentor đặt: "Bổ sung", "Cập nhật"...
    added_at: str = ""                        # thời điểm công bố cho học viên
    revision_of: str = ""                     # id bài cũ mà bài này là bản cập nhật
    release_id: str = ""                      # id thông báo đã công bố bài này


@dataclass
class ChapterOutline:
    id: str
    title: str
    lessons: list[LessonOutline] = field(default_factory=list)

    @property
    def minutes(self) -> int:
        return sum(l.minutes for l in self.lessons)


@dataclass
class CourseOutline:
    chapters: list[ChapterOutline] = field(default_factory=list)
    project_minutes: int = 0
    warnings: list[str] = field(default_factory=list)     # Transparency: bỏ gì, vì sao
    revision: int = 1
    edited_by_mentor: bool = False
    retired_ids: list[str] = field(default_factory=list)  # id đã xóa: không bao giờ cấp lại

    def all_lessons(self) -> list[LessonOutline]:
        return [l for c in self.chapters for l in c.lessons]

    @property
    def minutes(self) -> int:
        return sum(c.minutes for c in self.chapters)

    def find_lesson(self, lesson_id: str) -> tuple[ChapterOutline, int, LessonOutline]:
        for c in self.chapters:
            for i, l in enumerate(c.lessons):
                if l.id == lesson_id:
                    return c, i, l
        raise OutlineError(f"Không có bài '{lesson_id}'.")

    def find_chapter(self, chapter_id: str) -> ChapterOutline:
        for c in self.chapters:
            if c.id == chapter_id:
                return c
        raise OutlineError(f"Không có chương '{chapter_id}'.")


@dataclass
class Issue:
    level: str                                # error (chặn publish) | warning
    code: str
    message: str
    ref: str = ""                             # id bài/chương liên quan


# ---------- 2. AI/thuật toán đề xuất lộ trình ----------

def short_name(api: str) -> str:
    return api.split(".")[-1]


def default_objectives(group: Iterable[ApiItem]) -> list[str]:
    return [f"Biết {short_name(g.name)} dùng để làm gì và gọi đúng: {g.summary}".rstrip(": ") for g in group]


def build_outline(items: list[ApiItem], level: str = "beginner", budget_min: int = 840,
                  project_ratio: float = 0.2, pinned: Iterable[str] = ()) -> CourseOutline:
    """Đề xuất lộ trình. `pinned` = API bắt buộc phải có (vd API dùng trong mini-project của mentor)."""
    pinned = set(pinned)
    items = [replace(i, essential=True) if i.name in pinned else i for i in items]
    project_min = round(budget_min * project_ratio)
    learn_budget = budget_min - project_min

    kept, warnings = select_items(items, LearnerProfile("", "", level), learn_budget)
    groups = build_chapters(order_items(kept))
    units = sum(1 + 0.25 * (i.difficulty - 1) for ch in groups for g in ch for i in g)
    pool = learn_budget / units if units else 0

    chapters, n = [], 0
    for ci, ch in enumerate(groups, 1):
        lessons = []
        for group in ch:
            n += 1
            lessons.append(LessonOutline(
                id=f"L{n}", title=" + ".join(short_name(g.name) for g in group),
                api_names=[g.name for g in group], minutes=min(MAX_AI_LESSON_MINUTES, allocate_minutes(group, pool)),
                objectives=default_objectives(group), essential=any(g.essential for g in group)))
        chapters.append(ChapterOutline(id=f"C{ci}", title=ch[0][0].topic, lessons=lessons))
    return CourseOutline(chapters, project_min, warnings)


# ---------- 3. Mentor chỉnh sửa ----------

class OutlineEditor:
    """Chỉnh sửa tại chỗ. Mỗi thao tác hợp lệ tăng `revision` và đánh dấu `edited_by_mentor`."""

    def __init__(self, outline: CourseOutline):
        self.o = outline

    # -- helpers
    def _touch(self) -> "OutlineEditor":
        self.o.revision += 1
        self.o.edited_by_mentor = True
        return self

    def _next_id(self, prefix: str, existing: Iterable[str]) -> str:
        used = list(existing) + self.o.retired_ids
        nums = [int(x[len(prefix):]) for x in used if x.startswith(prefix) and x[len(prefix):].isdigit()]
        return f"{prefix}{max(nums, default=0) + 1}"

    @staticmethod
    def _title(t: str) -> str:
        t = (t or "").strip()
        if not t:
            raise OutlineError("Tiêu đề không được để trống.")
        return t[:120]

    @staticmethod
    def _pos(pos: Optional[int], n: int) -> int:
        if pos is None:
            return n
        if not 0 <= pos <= n:
            raise OutlineError(f"Vị trí {pos} nằm ngoài khoảng 0..{n}.")
        return pos

    # -- chương
    def add_chapter(self, title: str, position: Optional[int] = None) -> str:
        cid = self._next_id("C", (c.id for c in self.o.chapters))
        self.o.chapters.insert(self._pos(position, len(self.o.chapters)), ChapterOutline(cid, self._title(title)))
        self._touch()
        return cid

    def rename_chapter(self, chapter_id: str, title: str) -> "OutlineEditor":
        self.o.find_chapter(chapter_id).title = self._title(title)
        return self._touch()

    def move_chapter(self, chapter_id: str, position: int) -> "OutlineEditor":
        ch = self.o.find_chapter(chapter_id)
        pos = self._pos(position, len(self.o.chapters) - 1)     # kiểm tra TRƯỚC khi gỡ, lỗi thì không mất chương
        self.o.chapters.remove(ch)
        self.o.chapters.insert(pos, ch)
        return self._touch()

    def remove_chapter(self, chapter_id: str, move_lessons_to: Optional[str] = None) -> "OutlineEditor":
        ch = self.o.find_chapter(chapter_id)
        if ch.lessons:
            if not move_lessons_to:
                raise OutlineError(f"Chương '{chapter_id}' còn {len(ch.lessons)} bài: xóa bài trước hoặc chọn chương nhận bài.")
            if move_lessons_to == chapter_id:
                raise OutlineError("Chương nhận bài phải khác chương bị xóa.")
            self.o.find_chapter(move_lessons_to).lessons.extend(ch.lessons)
        self.o.chapters.remove(ch)
        self.o.retired_ids.append(ch.id)
        return self._touch()

    # -- bài
    def add_lesson(self, chapter_id: str, title: str, api_names: Optional[list[str]] = None, minutes: int = 20,
                   objectives: Optional[list[str]] = None, notes: str = "", position: Optional[int] = None) -> str:
        ch = self.o.find_chapter(chapter_id)
        lid = self._next_id("L", (l.id for l in self.o.all_lessons()))
        ch.lessons.insert(self._pos(position, len(ch.lessons)), LessonOutline(
            id=lid, title=self._title(title), api_names=list(api_names or []),
            minutes=max(MIN_LESSON_MINUTES, int(minutes)), objectives=list(objectives or []),
            notes=notes, origin="mentor"))
        self._touch()
        return lid

    def update_lesson(self, lesson_id: str, title: Optional[str] = None, minutes: Optional[int] = None,
                      objectives: Optional[list[str]] = None, notes: Optional[str] = None,
                      api_names: Optional[list[str]] = None, essential: Optional[bool] = None) -> "OutlineEditor":
        _, _, l = self.o.find_lesson(lesson_id)
        if title is not None:
            l.title = self._title(title)
        if minutes is not None:
            if int(minutes) < MIN_LESSON_MINUTES:
                raise OutlineError(f"Thời lượng tối thiểu {MIN_LESSON_MINUTES} phút.")
            l.minutes = int(minutes)
        if objectives is not None:
            l.objectives = [o.strip() for o in objectives if o and o.strip()]
        if notes is not None:
            l.notes = notes
        if api_names is not None:
            l.api_names = [a.strip() for a in api_names if a and a.strip()]
        if essential is not None:
            l.essential = bool(essential)
        l.origin = "mentor"
        return self._touch()

    def rename_lesson(self, lesson_id: str, title: str) -> "OutlineEditor":
        return self.update_lesson(lesson_id, title=title)

    def move_lesson(self, lesson_id: str, to_chapter: str, position: Optional[int] = None) -> "OutlineEditor":
        src, _, l = self.o.find_lesson(lesson_id)
        dst = self.o.find_chapter(to_chapter)
        pos = self._pos(position, len(dst.lessons) - (1 if dst is src else 0))   # kiểm tra TRƯỚC khi gỡ bài
        src.lessons.remove(l)
        dst.lessons.insert(pos, l)
        return self._touch()

    def remove_lesson(self, lesson_id: str) -> "OutlineEditor":
        ch, _, l = self.o.find_lesson(lesson_id)
        ch.lessons.remove(l)
        self.o.retired_ids.append(l.id)
        return self._touch()

    # -- áp dụng danh sách thao tác (JSON từ UI/CLI)
    def apply(self, ops: list[dict]) -> list[str]:
        """Mỗi op: {"op": "rename_lesson", "id": "L2", "title": "..."}. Dừng ở lỗi đầu tiên và báo vị trí.
        Trả về id mới tạo (nếu có)."""
        created = []
        for n, op in enumerate(ops, 1):
            try:
                created += self._apply_one(dict(op))
            except (OutlineError, KeyError, TypeError, ValueError) as e:
                raise OutlineError(f"Thao tác #{n} ({op.get('op')}): {e}") from e
        return created

    def _apply_one(self, op: dict) -> list[str]:
        name = op.pop("op")
        i = op.pop("id", None)
        if name == "add_chapter":
            return [self.add_chapter(op["title"], op.get("position"))]
        if name == "rename_chapter":
            self.rename_chapter(i, op["title"])
        elif name == "move_chapter":
            self.move_chapter(i, op["position"])
        elif name == "remove_chapter":
            self.remove_chapter(i, op.get("move_lessons_to"))
        elif name == "add_lesson":
            return [self.add_lesson(op["chapter"], op["title"], op.get("api_names"), op.get("minutes", 20),
                                    op.get("objectives"), op.get("notes", ""), op.get("position"))]
        elif name == "update_lesson":
            self.update_lesson(i, **{k: op[k] for k in ("title", "minutes", "objectives", "notes", "api_names", "essential") if k in op})
        elif name == "rename_lesson":
            self.rename_lesson(i, op["title"])
        elif name == "move_lesson":
            self.move_lesson(i, op["to_chapter"], op.get("position"))
        elif name == "remove_lesson":
            self.remove_lesson(i)
        else:
            raise OutlineError(f"Thao tác không hỗ trợ: {name}")
        return []


# ---------- 4. Kiểm tra lộ trình ----------

def validate_outline(outline: Optional[CourseOutline], api_items: Iterable[ApiItem] = (),
                     project_apis: Iterable[str] = ()) -> list[Issue]:
    """error = chặn publish; warning = chỉ nhắc mentor."""
    if outline is None or not outline.all_lessons():
        return [Issue("error", "outline_empty", "Khóa học chưa có bài nào: hãy tạo lộ trình bằng AI hoặc thêm bài thủ công.")]
    issues: list[Issue] = []
    lessons = outline.all_lessons()

    ids = [l.id for l in lessons] + [c.id for c in outline.chapters]
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        issues.append(Issue("error", "duplicate_id", f"Id '{dup}' bị trùng.", dup))
    for c in outline.chapters:
        if not c.lessons:
            issues.append(Issue("warning", "empty_chapter", f"Chương '{c.title}' chưa có bài nào.", c.id))
    for l in lessons:
        if l.minutes < MIN_LESSON_MINUTES:
            issues.append(Issue("error", "lesson_too_short", f"Bài '{l.title}' ngắn hơn {MIN_LESSON_MINUTES} phút.", l.id))
        if not l.objectives:
            issues.append(Issue("warning", "no_objectives", f"Bài '{l.title}' chưa có mục tiêu học tập.", l.id))
        if not l.api_names and not l.notes:
            issues.append(Issue("warning", "no_content_hint",
                                f"Bài '{l.title}' không gắn API và không có ghi chú: AI sẽ thiếu căn cứ để sinh nội dung.", l.id))

    # Thứ tự phụ thuộc: API cần học trước phải nằm ở bài đứng trước (hoặc cùng bài)
    pos = {}
    for n, l in enumerate(lessons):
        for a in l.api_names:
            pos.setdefault(a, n)
    for it in api_items:
        if it.name not in pos:
            continue
        for r in it.requires:
            if r in pos and pos[r] > pos[it.name]:
                issues.append(Issue("warning", "order",
                                    f"'{short_name(it.name)}' cần '{short_name(r)}' nhưng bài dạy '{short_name(r)}' nằm sau.",
                                    lessons[pos[it.name]].id))

    # API của mini-project phải được dạy
    for a in project_apis:
        if a not in pos:
            issues.append(Issue("error", "project_api_uncovered",
                                f"Mini-project dùng '{a}' nhưng chưa có bài nào dạy API này."))
    return issues
