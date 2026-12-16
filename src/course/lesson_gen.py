"""Sinh bài học THEO YÊU CẦU: chỉ gọi khi người học bắt đầu một bài.

Khác bản cũ (sinh cả khóa một lần): ở đây mỗi lần chỉ sinh MỘT bài, nên có thể dùng được
cấu hình của người học (trình độ) và kết quả các bài trước (điểm yếu cần ôn lại).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from learning_path import ApiItem, LearnerProfile, Lesson, LessonOutline, LessonWriter

from .models import Course, Enrollment

MAX_RECAP = 5


def build_extra_context(course: Course, lesson: LessonOutline, enrollment: Optional[Enrollment] = None) -> str:
    """Ngữ cảnh gửi thêm cho LLM: mục tiêu, ghi chú mentor, liên hệ với mini-project.
    Bài do MENTOR sinh dùng chung cho cả lớp nên `enrollment=None`: không có điểm yếu / bài đã học của riêng ai."""
    parts = []
    if lesson.objectives:
        parts.append("MỤC TIÊU BÀI (mentor đã duyệt, bài phải đạt các mục tiêu này):\n" + "\n".join(f"- {o}" for o in lesson.objectives))
    if lesson.notes.strip():
        parts.append(f"GHI CHÚ CỦA MENTOR (ưu tiên làm theo): {lesson.notes.strip()}")
    if enrollment is not None:
        weak, seen = [], set()
        for lid, p in enrollment.lessons.items():
            for a in p.weak_apis:
                if a not in seen and lid != lesson.id:
                    seen.add(a)
                    weak.append(a)
        if weak:
            parts.append("NGƯỜI HỌC CÒN YẾU Ở (có thể nhắc lại ngắn gọn 1-2 câu khi liên quan, không dạy lại cả bài): "
                         + ", ".join(weak[:MAX_RECAP]))
        done = [l.title for l in course.outline.all_lessons() if enrollment.lessons.get(l.id) and enrollment.lessons[l.id].status == "completed"]
        if done:
            parts.append("ĐÃ HỌC XONG: " + "; ".join(done[-6:]) + ". Chỉ dùng kiến thức đã học và API của bài này.")
    else:
        before = []
        for l in course.outline.all_lessons():
            if l.id == lesson.id:
                break
            before.append(l.title)
        if before:
            parts.append("CÁC BÀI ĐỨNG TRƯỚC TRONG LỘ TRÌNH: " + "; ".join(before[-6:]) + ". Chỉ dùng kiến thức của các bài đó và API của bài này.")
    mp = course.mini_project
    shared = [a for a in lesson.api_names if a in mp.allowed_apis]
    if mp.title and shared:
        parts.append(f"Cuối khóa người học làm mini-project '{mp.title}' có dùng: {', '.join(shared)}. "
                     "Ví dụ và bài tập nên hướng tới cách dùng thực tế này, KHÔNG sao chép đề mini-project.")
    mentor_refs = [f"{m.title} ({m.url})" for m in course.materials if m.url and m.kind in ("doc", "tutorial")][:5]
    if mentor_refs:
        parts.append("Tài liệu mentor chỉ định (có thể gợi ý người học đọc thêm): " + "; ".join(mentor_refs))
    return "\n\n".join(parts)


def _exam_known_questions(enrollment: Enrollment, lesson_ids: list[str]) -> list[str]:
    return [q["q"] for lid in lesson_ids if (p := enrollment.lessons.get(lid)) and p.content for q in p.content.quiz]


class LessonGenerator:
    def __init__(self, writer: LessonWriter):
        self.writer = writer

    def generate(self, course: Course, lesson: LessonOutline, enrollment: Optional[Enrollment] = None) -> tuple[Lesson, dict]:
        """Trả (bài học, metadata). metadata.degraded=True nghĩa là LLM lỗi và đây chỉ là nội dung dự phòng.
        `enrollment=None`: mentor sinh bài dùng chung (trình độ lấy từ khóa học)."""
        by_name = {i.name: i for i in course.api_items}
        group = [by_name.get(a) or ApiItem(a, lesson.title, lesson.title, 3) for a in lesson.api_names]
        if not group:                                           # bài mentor tự thêm, không gắn API
            group = [ApiItem(lesson.title, "; ".join(lesson.objectives) or lesson.title, lesson.title, 2)]
        profile = (LearnerProfile(course.library, course.version, enrollment.profile.level,
                                  enrollment.profile.days, enrollment.profile.minutes_per_day) if enrollment is not None
                   else LearnerProfile(course.library, course.version, course.level, 14, 60))

        failures_before = len(getattr(self.writer, "failures", []))
        content = self.writer.write(group, profile, build_extra_context(course, lesson, enrollment), contexts=course.api_context)
        new_failures = list(getattr(self.writer, "failures", []))[failures_before:]
        meta = {"source": getattr(self.writer, "source", "llm"),
                "degraded": bool(new_failures) or bool(getattr(self.writer, "fatal", None)),
                "warnings": new_failures, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        sources = [it.source_url for it in group if it.source_url]
        return Lesson(id=lesson.id, title=lesson.title, api_names=list(lesson.api_names), minutes=lesson.minutes,
                      sources=sources, **content), meta

    def generate_exam(self, course: Course, lessons: list[LessonOutline], enrollment: Enrollment) -> list[dict]:
        """AI ra bài kiểm tra cho một nhóm bài ĐÃ HỌC. Trả [] nếu writer không hỗ trợ (offline) hoặc AI lỗi,
        khi đó service dùng lại câu quiz của các bài. Mỗi câu có lesson_id thuộc nhóm."""
        write_exam = getattr(self.writer, "write_exam", None)
        if write_exam is None:
            return []
        by_name = {i.name: i for i in course.api_items}
        profile = LearnerProfile(course.library, course.version, enrollment.profile.level,
                                 enrollment.profile.days, enrollment.profile.minutes_per_day)
        items = []
        for lo in lessons:
            p = enrollment.lessons.get(lo.id)
            if p is None or p.content is None:
                continue
            group = [by_name.get(a) or ApiItem(a, lo.title, lo.title, 3) for a in lo.api_names] \
                or [ApiItem(lo.title, lo.title, lo.title, 2)]
            items.append({"id": lo.id, "title": lo.title, "group": group, "explanation": p.content.explanation,
                          "code_example": p.content.code_example, "weak": list(p.weak_apis),
                          "known": [q["q"] for q in p.content.quiz]})
        if not items:
            return []
        try:
            return write_exam(items, profile, contexts=course.api_context) or []
        except Exception:                                        # AI lỗi không được làm hỏng bài kiểm tra: dùng bản dự phòng
            return []
