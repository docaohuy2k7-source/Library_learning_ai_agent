"""Sinh bài học THEO YÊU CẦU: chỉ gọi khi người học bắt đầu một bài.

Khác bản cũ (sinh cả khóa một lần): ở đây mỗi lần chỉ sinh MỘT bài, nên có thể dùng được
cấu hình của người học (trình độ) và kết quả các bài trước (điểm yếu cần ôn lại).
"""
from __future__ import annotations

from datetime import datetime, timezone

from learning_path import ApiItem, LearnerProfile, Lesson, LessonOutline, LessonWriter

from .models import Course, Enrollment

MAX_RECAP = 5


def build_extra_context(course: Course, lesson: LessonOutline, enrollment: Enrollment) -> str:
    """Ngữ cảnh gửi thêm cho LLM: mục tiêu, ghi chú mentor, điểm yếu trước đó, liên hệ với mini-project."""
    parts = []
    if lesson.objectives:
        parts.append("MỤC TIÊU BÀI (mentor đã duyệt, bài phải đạt các mục tiêu này):\n" + "\n".join(f"- {o}" for o in lesson.objectives))
    if lesson.notes.strip():
        parts.append(f"GHI CHÚ CỦA MENTOR (ưu tiên làm theo): {lesson.notes.strip()}")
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
    mp = course.mini_project
    shared = [a for a in lesson.api_names if a in mp.allowed_apis]
    if mp.title and shared:
        parts.append(f"Cuối khóa người học làm mini-project '{mp.title}' có dùng: {', '.join(shared)}. "
                     "Ví dụ và bài tập nên hướng tới cách dùng thực tế này, KHÔNG sao chép đề mini-project.")
    mentor_refs = [f"{m.title} ({m.url})" for m in course.materials if m.url and m.kind in ("doc", "tutorial")][:5]
    if mentor_refs:
        parts.append("Tài liệu mentor chỉ định (có thể gợi ý người học đọc thêm): " + "; ".join(mentor_refs))
    return "\n\n".join(parts)


class LessonGenerator:
    def __init__(self, writer: LessonWriter):
        self.writer = writer

    def generate(self, course: Course, lesson: LessonOutline, enrollment: Enrollment) -> tuple[Lesson, dict]:
        """Trả (bài học, metadata). metadata.degraded=True nghĩa là LLM lỗi và đây chỉ là nội dung dự phòng."""
        by_name = {i.name: i for i in course.api_items}
        group = [by_name.get(a) or ApiItem(a, lesson.title, lesson.title, 3) for a in lesson.api_names]
        if not group:                                           # bài mentor tự thêm, không gắn API
            group = [ApiItem(lesson.title, "; ".join(lesson.objectives) or lesson.title, lesson.title, 2)]
        profile = LearnerProfile(course.library, course.version, enrollment.profile.level,
                                 enrollment.profile.days, enrollment.profile.minutes_per_day)

        failures_before = len(getattr(self.writer, "failures", []))
        content = self.writer.write(group, profile, build_extra_context(course, lesson, enrollment), contexts=course.api_context)
        new_failures = list(getattr(self.writer, "failures", []))[failures_before:]
        meta = {"source": getattr(self.writer, "source", "llm"),
                "degraded": bool(new_failures) or bool(getattr(self.writer, "fatal", None)),
                "warnings": new_failures, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        sources = [it.source_url for it in group if it.source_url]
        return Lesson(id=lesson.id, title=lesson.title, api_names=list(lesson.api_names), minutes=lesson.minutes,
                      sources=sources, **content), meta
