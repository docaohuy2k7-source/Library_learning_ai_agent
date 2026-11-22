"""Lưu trữ JSON theo thư mục: courses/<id>.json, enrollments/<id>.json. Ghi nguyên tử (tmp + replace)."""
from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
from pathlib import Path
from typing import Optional

from .models import Course, Enrollment
from .serde import from_dict, to_dict

_ID = re.compile(r"^[a-z0-9]{4,32}$")
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"     # bỏ ký tự dễ nhầm: I, L, O, 0, 1


def new_id() -> str:
    return secrets.token_hex(4)


def new_join_code() -> str:
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(6))


class NotFound(LookupError):
    pass


class CourseStore:
    def __init__(self, root: str | os.PathLike):
        self.root = Path(root)
        for d in ("courses", "enrollments"):
            (self.root / d).mkdir(parents=True, exist_ok=True)

    def _path(self, kind: str, id_: str) -> Path:
        if not _ID.match(id_ or ""):                      # chặn path traversal
            raise NotFound(f"Id không hợp lệ: {id_!r}")
        return self.root / kind / f"{id_}.json"

    def _write(self, path: Path, data: dict) -> None:
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def _read(self, path: Path, what: str) -> dict:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise NotFound(f"Không tìm thấy {what}.") from None

    # -- courses
    def save_course(self, c: Course) -> None:
        self._write(self._path("courses", c.id), to_dict(c))

    def load_course(self, course_id: str) -> Course:
        return from_dict(Course, self._read(self._path("courses", course_id), f"khóa học {course_id}"))

    def list_courses(self) -> list[Course]:
        return [from_dict(Course, json.loads(p.read_text(encoding="utf-8")))
                for p in sorted((self.root / "courses").glob("*.json"))]

    def find_by_code(self, code: str) -> Optional[Course]:
        code = (code or "").strip().upper()
        return next((c for c in self.list_courses() if c.status == "published" and c.join_code == code), None)

    # -- enrollments
    def save_enrollment(self, e: Enrollment) -> None:
        self._write(self._path("enrollments", e.id), to_dict(e))

    def load_enrollment(self, enrollment_id: str) -> Enrollment:
        return from_dict(Enrollment, self._read(self._path("enrollments", enrollment_id), f"ghi danh {enrollment_id}"))

    def list_enrollments(self, course_id: str = "", learner_id: str = "") -> list[Enrollment]:
        out = [from_dict(Enrollment, json.loads(p.read_text(encoding="utf-8")))
               for p in sorted((self.root / "enrollments").glob("*.json"))]
        return [e for e in out if (not course_id or e.course_id == course_id)
                and (not learner_id or e.learner_id == learner_id)]
