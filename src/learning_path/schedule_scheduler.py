"""Xếp lộ trình (CourseOutline) vào khung giờ rảnh hằng tuần của người học."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, List

WEEKDAYS = {"thứ 2": 0, "thứ 3": 1, "thứ 4": 2, "thứ 5": 3, "thứ 6": 4, "thứ 7": 5, "chủ nhật": 6, "cn": 6}
_TIME = r"(\d{1,2}):(\d{2})"


def _minutes(hhmm: str) -> int:
    m = re.fullmatch(_TIME, hhmm.strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ValueError(f"Giờ không hợp lệ: '{hhmm}' (dạng HH:MM).")
    return int(m.group(1)) * 60 + int(m.group(2))


def _hhmm(total: int) -> str:
    return f"{total // 60 % 24:02d}:{total % 60:02d}"


@dataclass
class TimeSlotDetail:
    day: str              # VD: "Thứ 3", "Chủ nhật"
    session: str          # Buổi: "Sáng", "Chiều", "Tối"
    start_time: str       # "19:00"
    end_time: str         # "21:00"

    @property
    def weekday(self) -> int:
        return WEEKDAYS[self.day.strip().lower()]

    @property
    def minutes(self) -> int:
        return _minutes(self.end_time) - _minutes(self.start_time)

    @classmethod
    def parse(cls, text: str) -> "TimeSlotDetail":
        """'Thứ 3 19:00-21:00' hoặc 'Thứ 5,Tối,19:00,21:00'. Buổi tự suy ra từ giờ bắt đầu nếu không ghi."""
        text = text.strip()
        if "," in text:
            parts = [p.strip() for p in text.split(",")]
            if len(parts) != 4:
                raise ValueError(f"Khung giờ phải có dạng 'Thứ 5,Tối,19:00,21:00': '{text}'")
            day, session, start, end = parts
        else:
            m = re.fullmatch(rf"(.+?)\s+{_TIME}\s*-\s*{_TIME}", text)
            if not m:
                raise ValueError(f"Khung giờ phải có dạng 'Thứ 3 19:00-21:00': '{text}'")
            day, start, end = m.group(1), f"{m.group(2)}:{m.group(3)}", f"{m.group(4)}:{m.group(5)}"
            session = ""
        if day.strip().lower() not in WEEKDAYS:
            raise ValueError(f"Thứ không hợp lệ: '{day}'.")
        s, e = _minutes(start), _minutes(end)
        if e <= s:
            raise ValueError(f"Giờ kết thúc phải sau giờ bắt đầu: '{text}'.")
        session = session or ("Sáng" if s < 12 * 60 else "Chiều" if s < 18 * 60 else "Tối")
        return cls(day.strip().title() if day.strip().lower() != "cn" else "Chủ nhật", session, _hhmm(s), _hhmm(e))


@dataclass
class UserAvailability:
    """Thời gian rảnh hằng tuần của người học."""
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
    week: int = 1
    part: str = ""        # "1/2" khi một bài dài hơn khung giờ và phải chia nhiều buổi


@dataclass
class Timetable:
    sessions: List[ScheduledSession] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        from dataclasses import asdict
        return asdict(self)

    def display(self):
        print("\n" + "=" * 65 + "\n THỜI KHÓA BIỂU HỌC TẬP \n" + "=" * 65)
        for s in self.sessions:
            part = f" (phần {s.part})" if s.part else ""
            print(f"• Tuần {s.week} - {s.day} ({s.session_name}) {s.time_slot}: {s.lesson_id} {s.lesson_title}{part} - {s.duration_minutes} phút")
        if self.warnings:
            print("Lưu ý:", "; ".join(self.warnings))


class ScheduleScheduler:
    """Đặt lần lượt từng bài vào các khung giờ rảnh; bài dài hơn khung thì chia sang buổi kế tiếp."""

    MAX_WEEKS = 52

    def __init__(self, availability: UserAvailability):
        self.availability = availability

    def generate_timetable(self, outline: Any, planned_days: int = 0, include_project: bool = True) -> Timetable:
        """`outline`: CourseOutline (hoặc đối tượng có .all_lessons() và .project_minutes)."""
        sessions: List[ScheduledSession] = []
        warnings: List[str] = []
        slots = sorted((s for s in self.availability.slots if s.minutes > 0), key=lambda s: (s.weekday, s.start_time))
        if not slots:
            return Timetable(sessions, ["Chưa có khung thời gian rảnh hợp lệ nào."])

        queue = [(l.id, l.title, l.minutes, list(l.api_names)) for l in outline.all_lessons()]
        if include_project and getattr(outline, "project_minutes", 0):
            queue.append(("PROJECT", "Mini-project", outline.project_minutes, []))

        week, si, free = 1, 0, slots[0].minutes
        used = 0                                              # phút đã dùng trong khung hiện tại
        for lid, title, minutes, apis in queue:
            chunks, left = [], minutes
            while left > 0:
                if free <= 0:                                  # sang khung kế tiếp (qua tuần nếu hết danh sách)
                    si += 1
                    if si == len(slots):
                        si, week = 0, week + 1
                        if week > self.MAX_WEEKS:
                            warnings.append(f"Lịch vượt quá {self.MAX_WEEKS} tuần; hãy thêm khung giờ rảnh.")
                            return Timetable(sessions, warnings)
                    free, used = slots[si].minutes, 0
                take = min(left, free)
                chunks.append((slots[si], week, used, take))
                used += take
                free -= take
                left -= take
            for n, (slot, wk, off, take) in enumerate(chunks, 1):
                start = _minutes(slot.start_time) + off
                sessions.append(ScheduledSession(
                    day=slot.day, session_name=slot.session, time_slot=f"{_hhmm(start)} - {_hhmm(start + take)}",
                    lesson_id=lid, lesson_title=title, duration_minutes=take, api_names=apis, week=wk,
                    part=f"{n}/{len(chunks)}" if len(chunks) > 1 else ""))

        if planned_days and sessions:
            last = sessions[-1]
            span = (last.week - 1) * 7 + WEEKDAYS[last.day.lower()] + 1
            if span > planned_days:
                warnings.append(f"Với các khung giờ này, khóa kết thúc sau khoảng {span} ngày, dài hơn {planned_days} ngày bạn dự định.")
        return Timetable(sessions, warnings)
