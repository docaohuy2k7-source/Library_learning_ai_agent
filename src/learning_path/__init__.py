"""Lộ trình học: khung lộ trình cho mentor (outline), chỉnh sửa, kiểm tra, lịch học, và chấm/giải thích mini-project.

Nội dung bài học (lý thuyết, bài tập, quiz) KHÔNG được sinh ở đây mà sinh theo yêu cầu khi người học bắt đầu bài
(course.lesson_gen + study_agent.writer).
"""
from .outline import (ChapterOutline, CourseOutline, Issue, LessonOutline, OutlineEditor, OutlineError,
                      build_outline, validate_outline)
from .planner import (ApiItem, LearnerProfile, Lesson, LessonWriter, LESSON_PROMPT, MockWriter)
from .schedule_scheduler import (ScheduledSession, ScheduleScheduler, TimeSlotDetail, Timetable, UserAvailability)

__all__ = ["ApiItem", "ChapterOutline", "CourseOutline", "Issue", "LearnerProfile", "Lesson", "LessonOutline",
           "LessonWriter", "LESSON_PROMPT", "MockWriter", "OutlineEditor", "OutlineError", "ScheduledSession",
           "ScheduleScheduler", "TimeSlotDetail", "Timetable", "UserAvailability", "build_outline",
           "validate_outline"]
