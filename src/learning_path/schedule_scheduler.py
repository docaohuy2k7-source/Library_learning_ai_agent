"""Module chuyên trách việc sắp xếp lịch học dựa trên StudyPlan và thời gian rảnh chi tiết."""
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import List, Any

@dataclass
class TimeSlotDetail:
    day: str              # VD: "Thứ 3", "Thứ 5"
    session: str          # Buổi: "Sáng", "Chiều", "Tối"
    start_time: str       # Giờ bắt đầu, VD: "19:00"
    end_time: str         # Giờ kết thúc, VD: "21:00"

@dataclass
class UserAvailability:
    """Thông tin thời gian rảnh chi tiết do người dùng cung cấp."""
    slots: List[TimeSlotDetail] = field(default_factory=list)

@dataclass
class ScheduledSession:
    day: str
    session_name: str
    time_slot: str
    lesson_id: str
    lesson_title: str
    duration_minutes: int
    api_names: List[str]

@dataclass
class Timetable:
    sessions: List[ScheduledSession] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def display(self):
        print("\n" + "="*65)
        print(" 📅 THỜI KHÓA BIỂU HỌC TẬP CÁ NHÂN HÓA (THEO BUỔI & GIỜ) ")
        print("="*65)
        for s in self.sessions:
            print(f"• [{s.day} - Buổi {s.session_name} | {s.time_slot}] Bài {s.lesson_id}: {s.lesson_title} ({s.duration_minutes} phút)")
            print(f"  └─ APIs học: {s.api_names}")
        print("="*65)
        if self.warnings:
            print(f"⚠️ Lưu ý: {self.warnings}")


class ScheduleScheduler:
    """Thuật toán phân bổ bài học vào các khung giờ rảnh chi tiết của người dùng."""
    
    def __init__(self, availability: UserAvailability):
        self.availability = availability

    def generate_timetable(self, study_plan: Any) -> Timetable:
        sessions: List[ScheduledSession] = []
        warnings: List[str] = []

        if not self.availability.slots:
            warnings.append("Người dùng chưa cung cấp khung thời gian rảnh nào.")
            return Timetable(sessions, warnings)

        # 1. Lấy toàn bộ danh sách bài học từ StudyPlan
        all_lessons = []
        for chapter in study_plan.chapters:
            for lesson in chapter.lessons:
                all_lessons.append(lesson)

        # 2. Phân bổ tuần tự bài học vào các khoảng thời gian rảnh (lặp vòng tròn nếu thiếu slot)
        slot_index = 0
        for lesson in all_lessons:
            current_slot = self.availability.slots[slot_index % len(self.availability.slots)]
            
            # Tính toán thời gian thực tế dựa trên thời lượng bài học và khung giờ rảnh
            start_dt = datetime.strptime(current_slot.start_time, "%H:%M")
            end_dt = start_dt + timedelta(minutes=lesson.minutes)
            time_slot_str = f"{start_dt.strftime('%H:%M')} - {end_dt.strftime('%H:%M')}"
            
            sessions.append(ScheduledSession(
                day=current_slot.day,
                session_name=current_slot.session,
                time_slot=time_slot_str,
                lesson_id=lesson.id,
                lesson_title=lesson.title,
                duration_minutes=lesson.minutes,
                api_names=lesson.api_names
            ))
            
            slot_index += 1

        return Timetable(sessions=sessions, warnings=warnings)
