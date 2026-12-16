"""Nghiệp vụ theo vai trò. MentorService soạn và xuất bản khóa; LearnerService học khóa đã xuất bản.

Quy tắc phân quyền:
* Mentor chỉ thao tác trên khóa của chính mình; không ghi danh học.
* Người học chỉ thấy khóa đã xuất bản (qua mã tham gia), chỉ đọc ghi danh của chính mình,
  và không bao giờ nhận lời giải mẫu, đáp án quiz chưa nộp hay code của test ẩn.
* Khóa đã xuất bản bị khóa cấu trúc (lộ trình, mini-project): người học đang học dựa trên đó.
  Muốn sửa lớn, mentor nhân bản thành bản nháp mới.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import shutil
from collections import Counter
from datetime import datetime, timezone
from typing import Iterable, Optional

from learning_path import (ChapterOutline, CourseOutline, Issue, Lesson, LessonOutline, OutlineEditor, ScheduleScheduler, TimeSlotDetail,
                           UserAvailability, validate_outline)
from learning_path.feedback import FeedbackWriter, HintTracker, ProjectSpec, RunResult, Sandbox, explain_submission
from learning_path.outline import short_name

from . import project as proj
from .lesson_gen import LessonGenerator
from .models import (Announcement, PendingChapter, PendingLesson, EXAM_MAX_CHAPTERS, EXAM_MAX_LESSONS, CHECKPOINT_QUESTIONS_PER_LESSON, MATERIAL_KINDS, PASS_AVG_STARS, Attachment, CheckpointAttempt, Course, EnvSetup, Enrollment, LearnerProfile, LessonDoc, LessonProgress,
                     Material, MiniProject, ProjectAttempt, Role, TestCase, User)
from .serde import from_dict, to_dict
from .store import CourseStore, new_id, new_join_code

MAX_CODE_CHARS = 50_000
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024
MAX_TEXT_UPLOAD = 200_000
ATTACHMENT_EXT = {".pdf", ".docx", ".doc", ".md", ".txt", ".csv", ".json", ".zip", ".png", ".jpg", ".jpeg", ".py", ".ipynb", ".xlsx", ".pptx"}
LANG_EXT = {"python": {".py"}, "c++": {".cpp", ".cc", ".cxx"}, "cpp": {".cpp", ".cc", ".cxx"}, "java": {".java"},
            "javascript": {".js", ".mjs"}, "typescript": {".ts"}}
ENV_LESSON_ID = proj.ENV_LESSON_ID
LESSON_NOT_READY_MSG = "Bài học chưa được tạo, hãy liên hệ mentor của bạn."


class CourseError(ValueError):
    pass


class CourseLocked(CourseError):
    pass


class LessonNotGenerated(CourseError):
    """Học viên mở bài mà mentor chưa sinh/duyệt nội dung. Học viên không bao giờ tự gọi LLM để sinh bài."""


class NotReady(CourseError):
    def __init__(self, issues: list[Issue]):
        super().__init__("Khóa học chưa đủ điều kiện xuất bản:\n" + "\n".join(f"- {i.message}" for i in issues))
        self.issues = issues


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _require(user: User, role: Role) -> None:
    if user.role != role:
        raise PermissionError(f"Chỉ {role.value} mới được thực hiện thao tác này (bạn là {user.role.value}).")


def _text(v, label: str, cap: int, required: bool = True) -> str:
    if not isinstance(v, str):
        raise CourseError(f"{label} phải là văn bản.")
    if required and not v.strip():
        raise CourseError(f"{label} không được để trống.")
    if len(v) > cap:
        raise CourseError(f"{label} dài quá {cap} ký tự.")
    return v


def _clean_quiz(raw) -> list[dict]:
    if not isinstance(raw, list) or len(raw) > 30:
        raise CourseError("Quiz phải là danh sách tối đa 30 câu.")
    out = []
    for n, q in enumerate(raw, 1):
        if not isinstance(q, dict):
            raise CourseError(f"Câu {n} không hợp lệ.")
        qq, aa = _text(q.get("q", ""), f"Câu {n}: nội dung", 2000), _text(q.get("answer", ""), f"Câu {n}: đáp án", 500)
        item = {"q": qq.strip(), "answer": aa.strip(), "type": "short_answer", "level": min(5, max(1, int(q.get("level") or 3)))}
        opts = q.get("options") or []
        if opts:
            if not isinstance(opts, list) or len(opts) < 2 or len(opts) > 6 or not all(isinstance(o, str) and o.strip() for o in opts):
                raise CourseError(f"Câu {n}: cần 2 đến 6 lựa chọn không rỗng.")
            opts = [o.strip() for o in opts]
            if item["answer"] not in opts:
                raise CourseError(f"Câu {n}: đáp án phải trùng một trong các lựa chọn.")
            item["options"], item["type"] = opts, "true_false" if q.get("type") == "true_false" else "multiple_choice"
        if str(q.get("explanation") or "").strip():
            item["explanation"] = str(q["explanation"]).strip()[:1000]
        out.append(item)
    return out


def _clean_exercises(raw) -> list[dict]:
    if not isinstance(raw, list) or len(raw) > 10:
        raise CourseError("Bài thực hành phải là danh sách tối đa 10 bài.")
    out = []
    for n, e in enumerate(raw, 1):
        if not isinstance(e, dict):
            raise CourseError(f"Bài thực hành {n} không hợp lệ.")
        item = {"title": _text(e.get("title", ""), f"Bài thực hành {n}: tên", 200).strip(),
                "level": min(5, max(1, int(e.get("level") or 3))),
                "instructions": _text(e.get("instructions", ""), f"Bài thực hành {n}: đề", 5000).strip(),
                "starter_code": _text(e.get("starter_code", ""), "Code mẫu", 10_000, required=False),
                "solution": _text(e.get("solution", ""), "Lời giải", 10_000, required=False),
                "hint": _text(e.get("hint", ""), "Gợi ý", 2000, required=False)}
        if str(e.get("expected_output") or "").strip():
            item["expected_output"] = str(e["expected_output"]).strip()[:5000]
        out.append(item)
    return out


def _attachment_file(store: CourseStore, c: Course, attachment_id: str):
    att = next((a for a in c.mini_project.attachments if a.id == attachment_id), None)
    path = store.root / "attachments" / c.id / (att.stored if att else "x")
    if att is None or not path.is_file():
        raise CourseError("Không có file đính kèm này.")
    return att, path


# =====================================================================================
#  MENTOR
# =====================================================================================

class MentorService:
    def __init__(self, store: CourseStore, user: User):
        _require(user, Role.MENTOR)
        self.store, self.user = store, user

    # -- truy cập
    def _own(self, course_id: str) -> Course:
        c = self.store.load_course(course_id)
        if c.mentor_id != self.user.id:
            raise PermissionError("Đây không phải khóa học của bạn.")
        return c

    def _draft(self, course_id: str) -> Course:
        c = self._own(course_id)
        if c.status != "draft":
            raise CourseLocked("Khóa đã xuất bản nên không sửa hay xóa bài đã có. Bạn vẫn thêm được bài/chương mới, "
                               "hoặc tạo bản cập nhật cho một bài (mục Cập nhật khóa học), rồi công bố cho học viên.")
        return c

    def _save(self, c: Course) -> Course:
        c.updated_at = _now()
        self.store.save_course(c)
        return c

    def get(self, course_id: str) -> Course:
        return self._own(course_id)

    def list_courses(self) -> list[Course]:
        return [c for c in self.store.list_courses() if c.mentor_id == self.user.id]

    # -- 1. thông tin khóa
    def create_course(self, title: str, library: str, language: str, version: str, level: str = "beginner",
                      description: str = "", target_minutes: int = 840, repository: str = "") -> Course:
        if not title.strip() or not re.fullmatch(r"[A-Za-z0-9_.\-]{1,50}", library.strip()):
            raise CourseError("Cần tiêu đề và tên thư viện hợp lệ (chữ, số, _ . -, tối đa 50 ký tự).")
        if not re.fullmatch(r"\d+(\.\d+){0,2}", version.strip()):
            raise CourseError("Phiên bản có dạng 2.2.2 hoặc 2.2.")
        if level not in ("beginner", "intermediate"):
            raise CourseError("level phải là beginner hoặc intermediate.")
        if not 120 <= target_minutes <= 60 * 60:
            raise CourseError("Tổng thời gian mục tiêu từ 120 phút đến 3600 phút.")
        c = Course(id=new_id(), mentor_id=self.user.id, title=title.strip(), library=library.strip(),
                   language=language.strip(), version=version.strip(), level=level, description=description.strip(),
                   target_minutes=target_minutes, repository=repository.strip(), created_at=_now())
        self._reset_env(c)
        return self._save(c)

    # -- 1b. môi trường do HỆ THỐNG dựng (mentor không cấu hình tay) + Bài 0
    def _reset_env(self, c: Course) -> None:
        """Dựng lại môi trường từ thư viện/ngôn ngữ/phiên bản của khóa và viết lại Bài 0. Xác định, không dùng LLM."""
        c.env = proj.default_env(c)
        old = c.lesson_docs.get(ENV_LESSON_ID)
        if old is None or not old.edited_by_mentor:
            c.lesson_docs[ENV_LESSON_ID] = LessonDoc(
                content=proj.env_lesson(c), generation={"source": "system", "degraded": False, "warnings": [], "at": _now()},
                updated_at=_now())

    def reset_env(self, course_id: str) -> Course:
        """Hệ thống dựng lại cấu hình môi trường (dùng được cả khi đã xuất bản: chỉ chạy lại bước tự động)."""
        c = self._own(course_id)
        self._reset_env(c)
        return self._save(c)

    def set_env_status(self, course_id: str, state: str, message: str = "") -> None:
        c = self._own(course_id)
        c.env_status = {"state": state, "message": message[:500], "at": _now()}
        self._save(c)

    # -- 2. tài liệu, thư viện, repo
    def add_material(self, course_id: str, kind: str, title: str, url: str = "", note: str = "") -> Material:
        c = self._own(course_id)                    # tài liệu thêm được cả khi đã xuất bản
        if kind not in MATERIAL_KINDS:
            raise CourseError(f"kind phải là một trong {MATERIAL_KINDS}.")
        if url and not re.fullmatch(r"https?://[^\s/]+\.[^\s/]+(/\S*)?", url.strip()):
            raise CourseError(f"Link không hợp lệ: {url}")
        if not title.strip():
            raise CourseError("Tài liệu cần có tiêu đề.")
        m = Material(new_id(), kind, title.strip(), url.strip(), note.strip())
        c.materials.append(m)
        if kind == "repo" and not c.repository and c.status == "draft":
            c.repository = m.url
        self._save(c)
        return m

    def remove_material(self, course_id: str, material_id: str) -> None:
        c = self._own(course_id)
        before = len(c.materials)
        c.materials = [m for m in c.materials if m.id != material_id]
        if len(c.materials) == before:
            raise CourseError(f"Không có tài liệu '{material_id}'.")
        self._save(c)

    # -- 3. môi trường
    def set_env(self, course_id: str, env: EnvSetup) -> list[Issue]:
        c = self._own(course_id)                    # sửa hướng dẫn môi trường được cả khi đã xuất bản
        c.env = env
        self._save(c)
        return proj.validate_env(env, c)

    # -- 4. mini-project + test case
    def set_mini_project(self, course_id: str, mp: MiniProject) -> list[Issue]:
        c = self._draft(course_id)
        mp.attachments = c.mini_project.attachments               # file đính kèm chỉ đổi qua API upload riêng
        c.mini_project = mp
        self._save(c)
        return proj.validate_mini_project(mp)

    # -- 4a. mentor tải file lên cho mini-project
    def _read_text_upload(self, filename: str, text: str, exts: tuple) -> str:
        name = (filename or "").strip().lower()
        if not any(name.endswith(e) for e in exts):
            raise CourseError(f"Chỉ nhận file {', '.join(exts)}.")
        if not isinstance(text, str) or "\x00" in text:
            raise CourseError("File không phải văn bản UTF-8.")
        if not text.strip() or len(text) > MAX_TEXT_UPLOAD:
            raise CourseError(f"File rỗng hoặc lớn hơn {MAX_TEXT_UPLOAD // 1000} KB.")
        return text

    def import_tests(self, course_id: str, filename: str, text: str) -> list[TestCase]:
        """File test case của mentor: .json (danh sách test hoặc {"tests": [...]}) hoặc .py (một file pytest = một test).
        Test trùng id thì thay thế, id mới thì thêm vào. Có lỗi ở bất kỳ test nào thì không thay đổi gì."""
        c = self._draft(course_id)
        text = self._read_text_upload(filename, text, (".json", ".py"))
        existing = {t.id for t in c.mini_project.test_cases}
        if filename.lower().endswith(".py"):
            stem = re.sub(r"[^A-Za-z0-9_]+", "_", filename.rsplit("/", 1)[-1][:-3]).strip("_") or "pytest"
            tid, k = f"t_{stem}", 1
            while tid in existing:
                k += 1
                tid = f"t_{stem}{k}"
            new = [TestCase(tid, stem, kind="pytest", code=text, description=f"Test từ file {filename}")]
        else:
            try:
                data = json.loads(text)
            except ValueError as e:
                raise CourseError(f"File JSON không hợp lệ: {e}") from None
            if isinstance(data, dict):
                data = data.get("tests") or data.get("test_cases")
            if not isinstance(data, list) or not data or not all(isinstance(x, dict) for x in data):
                raise CourseError("File JSON cần là danh sách test, hoặc đối tượng có khóa \"tests\".")
            new = []
            for n, x in enumerate(data, 1):
                x = dict(x)
                x.setdefault("id", f"t{len(existing) + n}")
                x.setdefault("name", str(x["id"]))
                if "expected_output" in x and "expected_stdout" not in x:      # tên gọi quen thuộc của sandbox
                    x["expected_stdout"] = x.pop("expected_output")
                if "kind" not in x:
                    x["kind"] = "io" if "expected_stdout" in x else "pytest"
                new.append(from_dict(TestCase, x))
        problems = [i.message for t in new for i in proj.validate_test_case(t)]
        ids = [t.id for t in new]
        problems += [f"Test id '{i}' bị trùng trong file." for i in sorted({i for i in ids if ids.count(i) > 1})]
        if problems:
            raise CourseError("Không nhập được file test: " + "; ".join(problems))
        keep = [t for t in c.mini_project.test_cases if t.id not in set(ids)]
        c.mini_project.test_cases = keep + new
        self._save(c)
        return new

    def import_statement(self, course_id: str, filename: str, text: str, mode: str = "replace") -> str:
        """File đề bài / yêu cầu dạng văn bản (.md, .txt) -> trường 'Mô tả đề bài'."""
        c = self._draft(course_id)
        text = self._read_text_upload(filename, text, (".md", ".txt")).strip()
        mp = c.mini_project
        mp.statement = (mp.statement.rstrip() + "\n\n" + text) if mode == "append" and mp.statement.strip() else text
        if not mp.title.strip():
            m = re.match(r"#\s+(.+)", text)
            mp.title = (m.group(1).strip() if m else filename.rsplit("/", 1)[-1].rsplit(".", 1)[0])[:120]
        self._save(c)
        return mp.statement

    def _attach_dir(self, course_id: str):
        return self.store.root / "attachments" / course_id

    def add_attachment(self, course_id: str, name: str, data: bytes, role: str = "requirements") -> Attachment:
        """File nhị phân/ văn bản đính kèm đề (PDF, DOCX...). Lưu trên đĩa, học viên tải về qua API có kiểm quyền."""
        c = self._draft(course_id)
        safe = re.sub(r"[^\w.\-]+", "_", (name or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1])[-80:].strip("._")
        ext = "." + safe.rsplit(".", 1)[-1].lower() if "." in safe else ""
        if not safe or ext not in ATTACHMENT_EXT:
            raise CourseError("Loại file không được nhận. Cho phép: " + ", ".join(sorted(ATTACHMENT_EXT)) + ".")
        if not data or len(data) > MAX_ATTACHMENT_BYTES:
            raise CourseError(f"File rỗng hoặc lớn hơn {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB.")
        if role not in ("requirements", "other"):
            raise CourseError("role phải là requirements hoặc other.")
        if len(c.mini_project.attachments) >= 10:
            raise CourseError("Tối đa 10 file đính kèm.")
        aid = new_id()
        d = self._attach_dir(course_id)
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{aid}_{safe}").write_bytes(data)
        att = Attachment(aid, safe, len(data), role, f"{aid}_{safe}")
        c.mini_project.attachments.append(att)
        self._save(c)
        return att

    def remove_attachment(self, course_id: str, attachment_id: str) -> None:
        c = self._draft(course_id)
        att = next((a for a in c.mini_project.attachments if a.id == attachment_id), None)
        if att is None:
            raise CourseError("Không có file đính kèm này.")
        c.mini_project.attachments.remove(att)
        (self._attach_dir(course_id) / att.stored).unlink(missing_ok=True)
        self._save(c)

    def attachment_file(self, course_id: str, attachment_id: str):
        c = self._own(course_id)
        return _attachment_file(self.store, c, attachment_id)

    def add_test_case(self, course_id: str, t: TestCase) -> list[Issue]:
        c = self._draft(course_id)
        if any(x.id == t.id for x in c.mini_project.test_cases):
            raise CourseError(f"Test '{t.id}' đã tồn tại.")
        issues = proj.validate_test_case(t)
        if issues:
            raise CourseError("; ".join(i.message for i in issues))
        c.mini_project.test_cases.append(t)
        self._save(c)
        return []

    def remove_test_case(self, course_id: str, test_id: str) -> None:
        c = self._draft(course_id)
        n = len(c.mini_project.test_cases)
        c.mini_project.test_cases = [t for t in c.mini_project.test_cases if t.id != test_id]
        if len(c.mini_project.test_cases) == n:
            raise CourseError(f"Không có test '{test_id}'.")
        self._save(c)

    def validate_tests_against_reference(self, course_id: str, sandbox: Sandbox) -> list[Issue]:
        """Chạy lời giải mẫu qua sandbox: mọi test phải đạt, nếu không thì test (hoặc lời giải) sai."""
        c = self._own(course_id)
        mp = c.mini_project
        if not mp.reference_solution.strip():
            return [Issue("error", "no_reference", "Cần lời giải mẫu để kiểm tra test case.")]
        run = sandbox.run(mp.reference_solution, proj.to_spec(c))
        out = [Issue("error", "reference_fails", f"Lời giải mẫu không qua test '{t.name}': {t.message or t.actual}", t.id)
               for t in run.tests if not t.passed]
        if run.status != "ok" and not out:
            out.append(Issue("error", "reference_run", f"Sandbox báo '{run.status}' khi chạy lời giải mẫu."))
        return out

    # -- 5. lộ trình do AI đề xuất, mentor chỉnh sửa
    def generate_roadmap(self, course_id: str, generator, overwrite: bool = False) -> CourseOutline:
        """`generator.generate(course)` đặt outline/api_items/api_context lên course (xem study_agent.roadmap)."""
        c = self._draft(course_id)
        if c.outline and c.outline.edited_by_mentor and not overwrite:
            raise CourseError("Bạn đã chỉnh sửa lộ trình. Tạo lại sẽ mất các chỉnh sửa; dùng overwrite=True để xác nhận.")
        generator.generate(c)
        self._save(c)
        return c.outline

    def edit_outline(self, course_id: str, ops: list[dict]) -> list[Issue]:
        """Áp dụng nguyên tử: một thao tác lỗi thì không thay đổi gì."""
        c = self._draft(course_id)
        if c.outline is None:
            raise CourseError("Chưa có lộ trình để sửa: hãy tạo lộ trình bằng AI hoặc dùng set_outline.")
        work = copy.deepcopy(c.outline)
        OutlineEditor(work).apply(ops)
        c.outline = work
        live = {l.id for l in work.all_lessons()} | {ENV_LESSON_ID}
        c.lesson_docs = {k: v for k, v in c.lesson_docs.items() if k in live}     # bài đã xóa thì bỏ nội dung của nó
        self._save(c)
        return self.review(course_id)

    def start_blank_outline(self, course_id: str) -> CourseOutline:
        """Mentor tự dựng lộ trình từ đầu (không dùng AI)."""
        c = self._draft(course_id)
        if c.outline is not None and c.outline.all_lessons():
            raise CourseError("Đã có lộ trình.")
        c.outline = CourseOutline(project_minutes=c.mini_project.estimated_minutes)
        self._save(c)
        return c.outline

    # -- 5b. nội dung từng bài: CHỈ mentor sinh bằng AI (hoặc tự soạn), duyệt rồi học viên mới nhận. Làm được cả khi đã xuất bản.
    def _lesson_title(self, c: Course, lesson_id: str):
        if lesson_id == ENV_LESSON_ID:
            return "Bài 0: Chuẩn bị môi trường", None
        if c.outline is None:
            raise CourseError("Chưa có lộ trình.")
        pend = next((pl.lesson for pl in c.pending_lessons if pl.lesson.id == lesson_id), None)
        lo = pend or c.outline.find_lesson(lesson_id)[2]
        return lo.title, lo

    def _frozen(self, c: Course, lesson_id: str) -> bool:
        """Bài đã công bố và ĐÃ có học viên mở (đã thấy nội dung): không được sửa/sinh lại nữa.
        Bài đã công bố nhưng chưa ai mở thì mentor vẫn sửa được (vd sửa lỗi AI trước khi học viên học tới)."""
        if c.status != "published" or lesson_id == ENV_LESSON_ID:
            return False
        if any(pl.lesson.id == lesson_id for pl in c.pending_lessons):
            return False
        return any((p := e.lessons.get(lesson_id)) is not None and p.content is not None
                   for e in self.store.list_enrollments(course_id=c.id))

    def _check_editable(self, c: Course, lesson_id: str) -> None:
        if self._frozen(c, lesson_id):
            raise CourseLocked("Bài này đã có học viên học nên không sửa được nữa. Hãy bấm “Tạo bản cập nhật”: "
                               "hệ thống thêm một bài mới ngay sau bài này (có nhãn và thời gian), bạn sửa ở đó rồi công bố.")

    def get_lesson(self, course_id: str, lesson_id: str) -> dict:
        c = self._own(course_id)
        title, lo = self._lesson_title(c, lesson_id)
        doc = c.lesson_docs.get(lesson_id)
        if doc is None and lesson_id == ENV_LESSON_ID:                # khóa cũ chưa có Bài 0: hiển thị bản dựng sẵn (chưa lưu)
            doc = LessonDoc(content=proj.env_lesson(c), generation={"source": "system", "degraded": False, "warnings": []})
        return {"id": lesson_id, "title": title, "kind": "env" if lesson_id == ENV_LESSON_ID else "lesson",
                "outline": to_dict(lo) if lo else None, "doc": to_dict(doc) if doc else None,
                "ready": bool(doc and doc.ready), "published": c.status == "published",
                "frozen": self._frozen(c, lesson_id),
                "pending": any(pl.lesson.id == lesson_id for pl in c.pending_lessons)}

    def generate_lesson(self, course_id: str, lesson_id: str, generator, overwrite: bool = False) -> dict:
        """Sinh nội dung bài (1 lần gọi LLM cho đúng bài này). Không ghi đè bài mentor đã sửa nếu không có overwrite."""
        c = self._own(course_id)
        title, lo = self._lesson_title(c, lesson_id)
        self._check_editable(c, lesson_id)
        old = c.lesson_docs.get(lesson_id)
        if old and old.edited_by_mentor and not overwrite:
            raise CourseError("Bạn đã chỉnh sửa bài này. Sinh lại sẽ mất các chỉnh sửa: hãy xác nhận ghi đè.")
        if old and old.ready and not overwrite:
            raise CourseError("Bài đã có nội dung. Hãy xác nhận ghi đè nếu muốn sinh lại.")
        if lesson_id == ENV_LESSON_ID:
            content, meta = proj.env_lesson(c), {"source": "system", "degraded": False, "warnings": [], "at": _now()}
        else:
            content, meta = generator.generate(c, lo)
        c.lesson_docs[lesson_id] = LessonDoc(content=content, generation=meta, edited_by_mentor=False, updated_at=_now())
        self._save(c)
        return self.get_lesson(course_id, lesson_id)

    def save_lesson(self, course_id: str, lesson_id: str, data: dict) -> dict:
        """Mentor sửa/ soạn tay nội dung bài (lý thuyết, ví dụ, quiz, bài tập). Học viên đã bắt đầu bài giữ bản cũ; ai chưa mở sẽ nhận bản mới."""
        c = self._own(course_id)
        title, lo = self._lesson_title(c, lesson_id)
        self._check_editable(c, lesson_id)
        doc = c.lesson_docs.get(lesson_id)
        base = doc.content if doc and doc.content else Lesson(
            id=lesson_id, title=title, api_names=list(lo.api_names) if lo else [], minutes=lo.minutes if lo else 15)
        base.explanation = _text(data.get("explanation", base.explanation), "Phần giảng", 30_000)
        base.code_example = _text(data.get("code_example", base.code_example), "Ví dụ code", 20_000, required=False)
        if lesson_id != ENV_LESSON_ID:
            base.quiz = _clean_quiz(data.get("quiz", base.quiz))
            base.exercises = _clean_exercises(data.get("exercises", base.exercises))
        base.verified = False                                                  # đã sửa tay thì code chưa được kiểm chứng lại
        c.lesson_docs[lesson_id] = LessonDoc(content=base, generation={"source": "mentor", "degraded": False, "warnings": [], "at": _now()},
                                             edited_by_mentor=True, updated_at=_now())
        self._save(c)
        return self.get_lesson(course_id, lesson_id)

    # -- 6. kiểm tra và xuất bản
    def review(self, course_id: str) -> list[Issue]:
        c = self._own(course_id)
        mp = c.mini_project
        issues = validate_outline(c.outline, c.api_items, mp.allowed_apis)
        issues += proj.validate_mini_project(mp)
        issues += proj.validate_env(c.env, c)
        if not c.materials and not c.repository:
            issues.append(Issue("warning", "no_materials", "Chưa có tài liệu hay repo: AI chỉ dựa vào nguồn tự tìm được."))
        if c.outline:
            todo = [l for l in c.outline.all_lessons() if not (c.lesson_docs.get(l.id) and c.lesson_docs[l.id].ready)]
            if todo:
                issues.append(Issue("warning", "lessons_not_generated",
                                    f"{len(todo)}/{len(c.outline.all_lessons())} bài chưa có nội dung. Vẫn xuất bản được; "
                                    "học viên mở bài đó sẽ thấy thông báo liên hệ mentor, và bạn có thể sinh bài sau khi xuất bản."))
            for l in c.outline.all_lessons():
                missing = [a for a in l.api_names if a not in c.api_context]
                if missing:
                    issues.append(Issue("warning", "no_evidence",
                                        f"Bài '{l.title}': {', '.join(short_name(a) for a in missing)} chưa có căn cứ từ research; "
                                        "bài sinh ra có thể thiếu chính xác.", l.id))
        return issues

    def publish(self, course_id: str) -> Course:
        c = self._draft(course_id)
        errors = [i for i in self.review(course_id) if i.level == "error"]
        if errors:
            raise NotReady(errors)
        c.status, c.published_at = "published", _now()
        c.join_code = c.join_code or new_join_code()
        while any(o.join_code == c.join_code and o.id != c.id for o in self.store.list_courses()):
            c.join_code = new_join_code()
        return self._save(c)

    def unpublish(self, course_id: str) -> Course:
        c = self._own(course_id)
        if self.store.list_enrollments(course_id=c.id):
            raise CourseLocked("Đã có người học tham gia nên không thể gỡ xuất bản. Hãy nhân bản thành bản nháp mới.")
        c.status, c.join_code, c.published_at = "draft", "", ""
        return self._save(c)

    def duplicate(self, course_id: str) -> Course:
        src = self._own(course_id)
        c = copy.deepcopy(src)
        c.id, c.status, c.join_code, c.published_at, c.created_at = new_id(), "draft", "", "", _now()
        c.title += " (bản sao)"
        src_dir = self._attach_dir(src.id)
        if src_dir.is_dir():
            shutil.copytree(src_dir, self._attach_dir(c.id))
        return self._save(c)

    # -- 7. theo dõi lớp
    # -- 7. cập nhật khóa ĐÃ xuất bản: chỉ THÊM (bài/chương mới, bản cập nhật của bài cũ), rồi công bố cho học viên
    def _published(self, course_id: str) -> Course:
        c = self._own(course_id)
        if c.status != "published" or c.outline is None:
            raise CourseError("Chỉ dùng cho khóa đã xuất bản. Khóa nháp thì sửa trực tiếp lộ trình.")
        return c

    @staticmethod
    def _next_id(c: Course, prefix: str) -> str:
        used = [l.id for l in c.outline.all_lessons()] + [ch.id for ch in c.outline.chapters] + c.outline.retired_ids
        used += [pl.lesson.id for pl in c.pending_lessons] + [pc.id for pc in c.pending_chapters]
        nums = [int(x[len(prefix):]) for x in used if x.startswith(prefix) and x[len(prefix):].isdigit()]
        return f"{prefix}{max(nums, default=0) + 1}"

    @staticmethod
    def _tag(tag: str, default: str) -> str:
        return ((tag or "").strip() or default)[:30]

    def _chapter_exists(self, c: Course, chapter_id: str) -> None:
        if not any(ch.id == chapter_id for ch in c.outline.chapters) and not any(pc.id == chapter_id for pc in c.pending_chapters):
            raise CourseError(f"Không có chương '{chapter_id}'.")

    def add_update_chapter(self, course_id: str, title: str) -> PendingChapter:
        c = self._published(course_id)
        pc = PendingChapter(self._next_id(c, "C"), _text(title, "Tên chương", 120), _now())
        c.pending_chapters.append(pc)
        self._save(c)
        return pc

    def add_update_lesson(self, course_id: str, chapter: str, title: str, minutes: int = 30, api_names=None,
                          objectives=None, notes: str = "", tag: str = "") -> LessonOutline:
        """Bài mới, đặt ở CUỐI chương (không chen vào giữa các bài đã công bố)."""
        c = self._published(course_id)
        self._chapter_exists(c, chapter)
        lo = LessonOutline(id=self._next_id(c, "L"), title=_text(title, "Tên bài", 120), minutes=self._minutes(minutes),
                           api_names=[a.strip() for a in (api_names or []) if a and a.strip()],
                           objectives=[o.strip() for o in (objectives or []) if o and o.strip()],
                           notes=str(notes or "")[:2000], origin="mentor", tag=self._tag(tag, "Bổ sung"))
        c.pending_lessons.append(PendingLesson(chapter=chapter, lesson=lo, created_at=_now()))
        self._save(c)
        return lo

    @staticmethod
    def _minutes(v) -> int:
        try:
            v = int(v)
        except (TypeError, ValueError):
            raise CourseError("Số phút phải là số nguyên.")
        if not 5 <= v <= 240:
            raise CourseError("Số phút từ 5 đến 240.")
        return v

    def revise_lesson(self, course_id: str, lesson_id: str, tag: str = "") -> LessonOutline:
        """“Sửa” bài đã công bố = thêm bản cập nhật ngay sau bài đó. Bài cũ giữ nguyên; nội dung cũ được chép sang để mentor sửa."""
        c = self._published(course_id)
        ch, _, old = c.outline.find_lesson(lesson_id)
        if any(pl.lesson.revision_of == lesson_id for pl in c.pending_lessons):
            raise CourseError("Bài này đã có một bản cập nhật chưa công bố: hãy sửa bản đó.")
        lo = LessonOutline(id=self._next_id(c, "L"), title=old.title, api_names=list(old.api_names), minutes=old.minutes,
                           objectives=list(old.objectives), notes=old.notes, essential=old.essential, origin="mentor",
                           tag=self._tag(tag, "Cập nhật"), revision_of=lesson_id)
        # đặt sau bài cũ và sau các bản cập nhật trước đó của nó (nếu có)
        after = lesson_id
        order = [l.id for l in ch.lessons]
        for l in ch.lessons[order.index(lesson_id) + 1:]:
            if l.revision_of == lesson_id:
                after = l.id
        c.pending_lessons.append(PendingLesson(chapter=ch.id, lesson=lo, after=after, created_at=_now()))
        src = c.lesson_docs.get(lesson_id)
        if src and src.content:
            doc = copy.deepcopy(src)
            doc.content.id, doc.edited_by_mentor, doc.updated_at = lo.id, True, _now()
            doc.generation = {"source": "copy", "copied_from": lesson_id, "degraded": False, "warnings": [], "at": _now()}
            c.lesson_docs[lo.id] = doc
        self._save(c)
        return lo

    def _pending(self, c: Course, lesson_id: str) -> PendingLesson:
        for pl in c.pending_lessons:
            if pl.lesson.id == lesson_id:
                return pl
        raise CourseLocked("Chỉ sửa được bài CHƯA công bố. Bài đã công bố thì hãy tạo bản cập nhật.")

    def update_pending_lesson(self, course_id: str, lesson_id: str, data: dict) -> LessonOutline:
        c = self._published(course_id)
        lo = self._pending(c, lesson_id).lesson
        if "title" in data:
            lo.title = _text(data["title"], "Tên bài", 120)
        if "minutes" in data:
            lo.minutes = self._minutes(data["minutes"])
        if "tag" in data:
            lo.tag = self._tag(data["tag"], "Cập nhật" if lo.revision_of else "Bổ sung")
        if "notes" in data:
            lo.notes = str(data["notes"] or "")[:2000]
        if "objectives" in data:
            lo.objectives = [o.strip() for o in data["objectives"] or [] if o and o.strip()]
        if "api_names" in data:
            lo.api_names = [a.strip() for a in data["api_names"] or [] if a and a.strip()]
        self._save(c)
        return lo

    def remove_pending_lesson(self, course_id: str, lesson_id: str) -> None:
        c = self._published(course_id)
        pl = self._pending(c, lesson_id)
        c.pending_lessons.remove(pl)
        c.lesson_docs.pop(lesson_id, None)
        c.outline.retired_ids.append(lesson_id)                     # id không cấp lại
        self._save(c)

    def remove_pending_chapter(self, course_id: str, chapter_id: str) -> None:
        c = self._published(course_id)
        pc = next((x for x in c.pending_chapters if x.id == chapter_id), None)
        if pc is None:
            raise CourseLocked("Chỉ xóa được chương CHƯA công bố.")
        if any(pl.chapter == chapter_id for pl in c.pending_lessons):
            raise CourseError("Chương còn bài chưa công bố: xóa các bài đó trước.")
        c.pending_chapters.remove(pc)
        c.outline.retired_ids.append(chapter_id)
        self._save(c)

    def release_updates(self, course_id: str, message: str = "") -> Announcement:
        """Công bố: gắn bài/chương đang chờ vào lộ trình, thêm vào tiến độ của MỌI học viên, gửi thông báo."""
        c = self._published(course_id)
        message = str(message or "").strip()[:2000]
        if not c.pending_lessons and not message:
            raise CourseError("Không có gì để công bố: hãy thêm bài mới, tạo bản cập nhật hoặc viết lời nhắn.")
        if any(pc.id not in {pl.chapter for pl in c.pending_lessons} for pc in c.pending_chapters):
            raise CourseError("Có chương mới chưa có bài nào: thêm bài vào chương đó hoặc xóa chương.")
        at = _now()
        ann = Announcement(id=f"A{len(c.announcements) + 1}", at=at, message=message)
        o = c.outline
        for pc in c.pending_chapters:                               # chương mới: luôn ở cuối lộ trình
            o.chapters.append(ChapterOutline(pc.id, pc.title))
            ann.chapters.append(pc.title)
        for pl in c.pending_lessons:
            lo = pl.lesson
            lo.added_at, lo.release_id = at, ann.id
            ch = o.find_chapter(pl.chapter)
            ids = [l.id for l in ch.lessons]
            ch.lessons.insert(ids.index(pl.after) + 1 if pl.after in ids else len(ch.lessons), lo)
            old_title = ""
            if lo.revision_of:
                try:
                    old_title = o.find_lesson(lo.revision_of)[2].title
                except Exception:
                    old_title = lo.revision_of
            ann.lessons.append({"id": lo.id, "title": lo.title, "tag": lo.tag, "revision_of": lo.revision_of,
                                "revision_title": old_title, "chapter": ch.title})
        o.revision += 1
        new_ids = {pl.lesson.id for pl in c.pending_lessons}
        c.pending_lessons, c.pending_chapters = [], []
        c.announcements.append(ann)
        self._save(c)

        order = main_order(c)
        revisions = {l.id for l in o.all_lessons() if l.revision_of}
        for e in self.store.list_enrollments(course_id=c.id):
            for lid in new_ids & revisions:                          # bản cập nhật: mở ngay cho mọi học viên
                e.lessons.setdefault(lid, LessonProgress(lid, status="available"))
            prev_done = True                                         # bài chính: mở nếu đã xong bài chính đứng trước
            for lid in order:
                if lid in new_ids and lid not in e.lessons:
                    e.lessons[lid] = LessonProgress(lid, status="available" if prev_done else "locked")
                prev_done = lesson_done(c, e, lid)
            e.outline_revision = o.revision
            self.store.save_enrollment(e)
        return ann

    def dashboard(self, course_id: str) -> dict:
        c = self._own(course_id)
        rows, weak = [], Counter()
        for e in self.store.list_enrollments(course_id=c.id):
            done = [p for p in e.lessons.values() if p.status == "completed"]
            stars = [p.avg_stars for p in done]
            for p in e.lessons.values():
                weak.update(p.weak_apis)
            rows.append({"learner": e.learner_id, "completed": len(done), "lessons": len(e.lessons),
                         "avg_stars": round(sum(stars) / len(stars), 2) if stars else 0.0,
                         "project": e.project_status, "project_attempts": len(e.project_attempts)})
        return {"course": c.title, "status": c.status, "join_code": c.join_code, "learners": rows,
                "common_weak_apis": weak.most_common(5)}


# =====================================================================================
#  LEARNER
# =====================================================================================

def _norm(s: str) -> str:
    s = re.sub(r"\s+", " ", str(s).strip().lower())
    return s[:-2] if s.endswith("()") else s


def canon_output(s: str) -> str:
    """Chuẩn hóa kết quả in ra trước khi so: bỏ khoảng trắng thừa cuối dòng và coi mọi địa chỉ bộ nhớ (0x7f3a..., 0x...) là như nhau,
    vì `print(df.groupby(...))` in ra địa chỉ khác nhau mỗi lần chạy."""
    s = re.sub(r"0x[0-9a-fA-F.…]*", "0x", str(s))
    return "\n".join(x.rstrip() for x in s.strip().splitlines())


def hide_answers(lesson: Lesson) -> dict:
    """Bản bài học gửi cho người học: bỏ đáp án quiz và lời giải bài tập (đáp án chỉ trả sau khi nộp)."""
    d = to_dict(lesson)
    for q in d.get("quiz", []):
        q.pop("answer", None)
        q.pop("explanation", None)
    for e in d.get("exercises", []):
        e.pop("solution", None)
        e.pop("expected_output", None)
        e.pop("_expected", None)
    return d



def root_lesson(course: Course, lesson_id: str) -> str:
    """Bài gốc của một bản cập nhật (bản cập nhật của bản cập nhật vẫn quy về bài gốc đầu tiên)."""
    seen = set()
    while lesson_id not in seen:
        seen.add(lesson_id)
        try:
            lo = course.outline.find_lesson(lesson_id)[2]
        except Exception:
            return lesson_id
        if not lo.revision_of:
            return lesson_id
        lesson_id = lo.revision_of
    return lesson_id


def main_order(course: Course) -> list[str]:
    """Chuỗi bài chính để mở khóa lần lượt. Bản cập nhật KHÔNG nằm trong chuỗi: luôn mở sẵn, học lúc nào cũng được."""
    return [l.id for l in course.outline.all_lessons() if not l.revision_of]


def lesson_done(course: Course, e: Enrollment, lesson_id: str) -> bool:
    """Bài chính coi là xong khi đạt chính nó HOẶC một bản cập nhật của nó."""
    return any(p.status == "completed" and root_lesson(course, lid) == lesson_id for lid, p in e.lessons.items())


def checkpoint_groups(course: Course) -> list[dict]:
    """Chia lộ trình thành các nút KIỂM TRA: mỗi nút ôn 1-2 chương liền nhau (đủ EXAM_MAX_LESSONS bài thì chốt sớm).
    Nhóm cuối chỉ có 1 bài thì gộp vào nhóm trước; cả khóa dưới 2 bài thì không có nút kiểm tra."""
    groups, ids, titles = [], [], []
    for ch in course.outline.chapters:
        base = [l.id for l in ch.lessons if not l.release_id]     # bài gốc; bài cập nhật xếp nhóm riêng bên dưới
        if not base:
            continue
        ids += base
        titles.append(ch.title)
        if len(titles) >= EXAM_MAX_CHAPTERS or len(ids) >= EXAM_MAX_LESSONS:
            groups.append((ids, titles))
            ids, titles = [], []
    if ids:
        groups.append((ids, titles))
    if len(groups) > 1 and len(groups[-1][0]) < 2:
        last = groups.pop()
        groups[-1] = (groups[-1][0] + last[0], groups[-1][1] + last[1])
    groups = [g for g in groups if len(g[0]) >= 2]
    out = [{"id": f"K{n}", "title": "Kiểm tra: " + " + ".join(t), "lessons": i, "after": i[-1]}
           for n, (i, t) in enumerate(groups, 1)]
    order = [l.id for l in course.outline.all_lessons()]
    for ann in course.announcements:                                # mỗi đợt cập nhật có từ 2 bài: một bài kiểm tra riêng
        ids = [l.id for l in course.outline.all_lessons() if l.release_id == ann.id]
        if len(ids) >= 2:
            ids.sort(key=order.index)
            out.append({"id": f"K{ann.id}", "title": f"Kiểm tra: cập nhật {ann.at[:10]}", "lessons": ids,
                        "after": max(ids, key=order.index)})
    return out


class LearnerService:
    def __init__(self, store: CourseStore, user: User, lesson_generator: Optional[LessonGenerator] = None):
        _require(user, Role.LEARNER)
        self.store, self.user, self.gen = store, user, lesson_generator

    # -- truy cập
    def _mine(self, enrollment_id: str) -> tuple[Enrollment, Course]:
        e, c = self._mine_raw(enrollment_id)
        stale = [lid for lid, p in e.lessons.items() if p.status == "locked" and lid != root_lesson(c, lid)]
        if stale:                                                   # dữ liệu cũ: bản cập nhật còn bị khóa => mở
            for lid in stale:
                e.lessons[lid].status = "available"
            self.store.save_enrollment(e)
        return e, c

    def _mine_raw(self, enrollment_id: str) -> tuple[Enrollment, Course]:
        e = self.store.load_enrollment(enrollment_id)
        if e.learner_id != self.user.id:
            raise PermissionError("Đây không phải khóa học của bạn.")
        return e, self.store.load_course(e.course_id)

    def my_enrollments(self) -> list[Enrollment]:
        return self.store.list_enrollments(learner_id=self.user.id)

    # -- 1. tham gia khóa
    def join(self, join_code: str, level: str = "beginner", days: int = 14, minutes_per_day: int = 60) -> Enrollment:
        c = self.store.find_by_code(join_code)
        if c is None:
            raise CourseError("Mã tham gia không đúng hoặc khóa chưa được xuất bản.")
        if level not in ("beginner", "intermediate"):
            raise CourseError("Trình độ phải là beginner hoặc intermediate.")
        if not 1 <= days <= 60 or not 15 <= minutes_per_day <= 240:
            raise CourseError("Số ngày từ 1 đến 60, số phút mỗi ngày từ 15 đến 240.")
        existing = [e for e in self.my_enrollments() if e.course_id == c.id]
        if existing:
            return existing[0]
        lessons = {l.id: LessonProgress(l.id, status="available" if l.revision_of else "locked") for l in c.outline.all_lessons()}
        first = main_order(c)[0]
        lessons[first].status = "available"           # bài đầu + các bản cập nhật mở; KHÔNG có nội dung nào được sinh lúc này
        e = Enrollment(id=new_id(), course_id=c.id, learner_id=self.user.id,
                       profile=LearnerProfile(c.library, c.version, level, days, minutes_per_day),
                       outline_revision=c.outline.revision, lessons=lessons, joined_at=_now(),
                       read_announcements=[a.id for a in c.announcements])
        self.store.save_enrollment(e)
        return e

    # -- 2. tổng quan (không chứa nội dung bài)
    def overview(self, enrollment_id: str) -> dict:
        e, c = self._mine(enrollment_id)
        total = c.outline.minutes + (c.mini_project.estimated_minutes or c.outline.project_minutes)
        budget = e.profile.days * e.profile.minutes_per_day
        notes = []
        if total > budget:
            notes.append(f"Khóa cần khoảng {total} phút, quỹ thời gian của bạn là {budget} phút "
                         f"({e.profile.days} ngày × {e.profile.minutes_per_day} phút): bạn có thể cần thêm "
                         f"{-(-(total - budget) // e.profile.minutes_per_day)} ngày.")
        return {
            "course": {"id": c.id, "title": c.title, "library": c.library, "version": c.version, "description": c.description},
            "profile": to_dict(e.profile), "notes": notes,
            "chapters": [{"id": ch.id, "title": ch.title, "lessons": [
                {"id": l.id, "title": l.title, "minutes": l.minutes, "objectives": l.objectives,
                 "status": e.lessons[l.id].status, "avg_stars": e.lessons[l.id].avg_stars,
                 "generated": bool(c.lesson_docs.get(l.id) and c.lesson_docs[l.id].ready),
                 "tag": l.tag, "added_at": l.added_at, "revision_of": l.revision_of,
                 "revised_by": [x.id for x in c.outline.all_lessons() if x.revision_of == l.id and x.id in e.lessons],
                 "new": bool(l.release_id) and l.release_id not in e.read_announcements}
                for l in ch.lessons if l.id in e.lessons]} for ch in c.outline.chapters],
            "announcements": [{**to_dict(a), "read": a.id in e.read_announcements} for a in reversed(c.announcements)],
            "unread": sum(1 for a in c.announcements if a.id not in e.read_announcements),
            "lesson0": {"id": ENV_LESSON_ID, "title": "Bài 0: Chuẩn bị môi trường", "minutes": 15},
            "environment": to_dict(c.env),
            "materials": [to_dict(m) for m in c.materials],
            "project": {"status": e.project_status, "title": c.mini_project.title,
                        "attempts": len(e.project_attempts)},
            "checkpoints": [self._checkpoint_row(e, g) for g in checkpoint_groups(c)],
        }

    def mark_announcements_read(self, enrollment_id: str) -> int:
        e, c = self._mine(enrollment_id)
        e.read_announcements = sorted(set(e.read_announcements) | {a.id for a in c.announcements})
        self.store.save_enrollment(e)
        return 0

    def timetable(self, enrollment_id: str, slots: Iterable[str]):
        e, c = self._mine(enrollment_id)
        avail = UserAvailability([TimeSlotDetail.parse(s) for s in slots])
        return ScheduleScheduler(avail).generate_timetable(c.outline, planned_days=e.profile.days)

    # -- 3. bài học do MENTOR sinh và duyệt. Học viên chỉ nhận bản đã có; không bao giờ gọi LLM.
    def start_lesson(self, enrollment_id: str, lesson_id: str) -> dict:
        """Mở bài. Lần đầu mở, sao chép nội dung mentor đã duyệt vào tiến độ của người học (bản chụp: mentor sửa sau không làm lệch quiz
        người học đang làm). Mentor chưa sinh bài => LessonNotGenerated."""
        e, c = self._mine(enrollment_id)
        if lesson_id == ENV_LESSON_ID:                               # Bài 0: không có quiz, không khóa/mở bài nào
            doc = c.lesson_docs.get(ENV_LESSON_ID)
            content = doc.content if doc and doc.content else proj.env_lesson(c)
            return {"lesson": hide_answers(content), "generation": (doc.generation if doc else {"source": "system"}),
                    "status": "available", "exercises_done": [], "kind": "env"}
        p = e.lessons.get(lesson_id)
        if p is None:
            raise CourseError(f"Không có bài '{lesson_id}'.")
        if p.status == "locked":
            raise CourseError("Bài này chưa mở: hãy đạt quiz của bài trước (trung bình từ 3,5 sao).")
        if p.content is None:
            doc = c.lesson_docs.get(lesson_id)
            if doc is None or not doc.ready:
                raise LessonNotGenerated(LESSON_NOT_READY_MSG)
            p.content, p.generation = copy.deepcopy(doc.content), dict(doc.generation)
            p.status = "in_progress"
            p.started_at = p.started_at or _now()
        elif p.status == "available":
            p.status = "in_progress"
        self.store.save_enrollment(e)
        return {"lesson": hide_answers(p.content), "generation": p.generation, "status": p.status,
                "exercises_done": p.exercises_done}

    # -- 4. quiz
    def submit_quiz(self, enrollment_id: str, lesson_id: str, answers: dict) -> dict:
        """answers: {chỉ_số_câu: [lần_thử_1, lần_thử_2]}; mảng rỗng = bỏ qua.
        Sao: đúng lần 1 = 5, đúng lần 2 = 3, còn lại = 1. Đạt khi trung bình >= 3,5 sao."""
        e, c = self._mine(enrollment_id)
        p = e.lessons.get(lesson_id)
        if p is None or p.content is None or p.status == "locked":
            raise CourseError("Hãy bắt đầu bài học trước khi làm quiz.")
        quiz = p.content.quiz
        answers = {str(k): v for k, v in answers.items()}
        missing = [i for i in range(len(quiz)) if str(i) not in answers]
        if missing:
            raise CourseError(f"Chưa trả lời các câu: {[i + 1 for i in missing]}.")
        outline_lesson = c.outline.find_lesson(lesson_id)[2]

        stars, review, weak = {}, [], []
        for i, q in enumerate(quiz):
            attempts = (answers[str(i)] or [])[:2]
            right = _norm(q["answer"])
            s = 5 if len(attempts) >= 1 and _norm(attempts[0]) == right else \
                3 if len(attempts) >= 2 and _norm(attempts[1]) == right else 1
            stars[str(i)] = s
            review.append({"index": i, "stars": s, "answer": q["answer"], "explanation": q.get("explanation", "")})
            if s < 4:
                hits = [a for a in outline_lesson.api_names
                        if short_name(a).lower() in (q["q"] + " " + q["answer"]).lower()]
                weak += hits or outline_lesson.api_names
        avg = round(sum(stars.values()) / len(stars), 2) if stars else 0.0
        passed = bool(quiz) and avg >= PASS_AVG_STARS

        p.quiz_attempts += 1
        if p.status == "completed" and avg <= p.avg_stars:      # giữ điểm tốt nhất, không hạ bài đã đạt
            pass
        else:
            p.stars, p.avg_stars = stars, avg
            p.weak_apis = sorted(set(weak))
        unlocked, project_unlocked = [], False
        if passed and p.status != "completed":
            p.status, p.completed_at = "completed", _now()
            order = main_order(c)                                   # đạt bản cập nhật = đạt bài gốc của nó
            root = root_lesson(c, lesson_id)
            nxt = order.index(root) + 1 if root in order else len(order)
            if nxt < len(order) and order[nxt] in e.lessons and e.lessons[order[nxt]].status == "locked":
                e.lessons[order[nxt]].status = "available"
                unlocked.append(order[nxt])
            if all(lesson_done(c, e, lid) for lid in order if lid in e.lessons) and e.project_status == "locked":
                e.project_status, project_unlocked = "available", True
        self.store.save_enrollment(e)
        return {"stars": stars, "avg_stars": avg, "passed": passed, "review": review,
                "weak_apis": sorted(set(weak)), "unlocked_lessons": unlocked, "project_unlocked": project_unlocked}

    # -- 4b. bài kiểm tra nhỏ: ôn lại một nhóm bài đã học (dùng lại câu quiz đã sinh, không gọi LLM, không chặn việc học tiếp)
    def _checkpoint_row(self, e: Enrollment, g: dict) -> dict:
        done = all(e.lessons[i].status == "completed" for i in g["lessons"])
        tries = e.checkpoints.get(g["id"], [])
        passed = [t for t in tries if t.passed]
        return {"id": g["id"], "title": g["title"], "lessons": g["lessons"], "after": g["after"],
                "status": "completed" if passed else "available" if done else "locked",
                "attempts": len(tries), "best_avg": max((t.avg_stars for t in tries), default=0.0)}

    def _checkpoint(self, enrollment_id: str, cid: str):
        e, c = self._mine(enrollment_id)
        g = next((x for x in checkpoint_groups(c) if x["id"] == cid), None)
        if g is None:
            raise CourseError("Không có bài kiểm tra này.")
        if self._checkpoint_row(e, g)["status"] == "locked":
            raise CourseError("Hoàn thành (đạt quiz) tất cả các bài trong nhóm để mở bài kiểm tra nhỏ.")
        return e, c, g

    def _bank_questions(self, e: Enrollment, c: Course, g: dict, n: int) -> list[dict]:
        """Dự phòng khi không có AI: lấy lại câu quiz của các bài. Mỗi bài tối đa CHECKPOINT_QUESTIONS_PER_LESSON câu:
        ưu tiên câu từng làm yếu (< 4 sao), phần còn lại xoay vòng theo số lần đã làm."""
        out = []
        for lid in g["lessons"]:
            p = e.lessons[lid]
            quiz = p.content.quiz if p.content else []
            weak = [i for i in range(len(quiz)) if p.stars.get(str(i), 5) < 4]
            rest = [i for i in range(len(quiz)) if i not in weak]
            if rest:
                k = (n * CHECKPOINT_QUESTIONS_PER_LESSON) % len(rest)
                rest = rest[k:] + rest[:k]
            for i in (weak + rest)[:CHECKPOINT_QUESTIONS_PER_LESSON]:
                out.append({**copy.deepcopy(quiz[i]), "lesson_id": lid})
        return out

    def _exam_set(self, e: Enrollment, c: Course, g: dict) -> dict:
        """Bộ câu hỏi hiện tại của bài kiểm tra. Mỗi LẦN LÀM (sau khi nộp xong lần trước) AI sinh bộ câu mới dựa trên các bài đã học;
        tải lại trang giữa chừng vẫn ra đúng bộ đó. AI lỗi/offline thì dùng lại câu quiz của các bài (source='bank')."""
        n = len(e.checkpoints.get(g["id"], []))
        cur = e.exams.get(g["id"])
        if cur and cur.get("attempt") == n and cur.get("questions"):
            return cur
        qs, source = [], "bank"
        if self.gen is not None:
            lessons = [c.outline.find_lesson(lid)[2] for lid in g["lessons"]]
            qs = self.gen.generate_exam(c, lessons, e)
            source = "ai"
        if not qs:
            qs, source = self._bank_questions(e, c, g, n), "bank"
        titles = {lid: c.outline.find_lesson(lid)[2].title for lid in g["lessons"]}
        for i, q in enumerate(qs):
            q["ref"] = f"E{n + 1}.{i}"
            q["lesson_title"] = titles.get(q["lesson_id"], "")
        cur = {"attempt": n, "source": source, "questions": qs}
        e.exams[g["id"]] = cur
        self.store.save_enrollment(e)
        return cur

    def checkpoint(self, enrollment_id: str, checkpoint_id: str) -> dict:
        e, c, g = self._checkpoint(enrollment_id, checkpoint_id)
        ex = self._exam_set(e, c, g)
        if not ex["questions"]:
            raise CourseError("Các bài trong nhóm chưa có câu hỏi để kiểm tra.")
        row = self._checkpoint_row(e, g)
        qs = [{"ref": q["ref"], "lesson_id": q["lesson_id"], "lesson_title": q["lesson_title"], "q": q["q"],
               "type": q.get("type", ""), "level": q.get("level", 1), "options": q.get("options") or []}
              for q in ex["questions"]]
        return {**row, "questions": qs, "source": ex["source"], "pass_avg_stars": PASS_AVG_STARS}   # KHÔNG kèm đáp án

    def _checkpoint_key(self, e: Enrollment, g: dict, ref: str) -> dict:
        q = next((x for x in (e.exams.get(g["id"]) or {}).get("questions", []) if x["ref"] == str(ref)), None)
        if q is None:
            raise CourseError("Câu hỏi không thuộc bài kiểm tra này.")
        return q

    def check_checkpoint_answer(self, enrollment_id: str, checkpoint_id: str, ref: str, answer: str, reveal: bool = False) -> dict:
        """Kiểm tra MỘT câu để phản hồi ngay; đáp án chỉ trả khi đúng hoặc khi người học bỏ qua/hết lượt (reveal)."""
        e, _, g = self._checkpoint(enrollment_id, checkpoint_id)
        q = self._checkpoint_key(e, g, ref)
        ok = _norm(answer) == _norm(q["answer"])
        out = {"correct": ok}
        if ok or reveal:
            out.update(answer=q["answer"], explanation=q.get("explanation", ""))
        return out

    def submit_checkpoint(self, enrollment_id: str, checkpoint_id: str, answers: dict) -> dict:
        """answers: {ref: [lần_thử_1, lần_thử_2]} cho đúng các câu đã được giao. Cùng quy tắc sao như quiz bài học.
        Không mở/khóa gì cả; chỉ ghi kết quả và chỉ ra bài nên xem lại."""
        e, c, g = self._checkpoint(enrollment_id, checkpoint_id)
        given = {q["ref"]: q for q in self._exam_set(e, c, g)["questions"]}
        answers = {str(k): v for k, v in answers.items()}
        if set(answers) != set(given):
            raise CourseError("Bài làm không khớp với các câu đã giao; hãy tải lại bài kiểm tra.")
        stars, review, weak_lessons = {}, [], []
        for ref, q in given.items():
            key = self._checkpoint_key(e, g, ref)
            attempts = (answers[ref] or [])[:2]
            right = _norm(key["answer"])
            s = 5 if len(attempts) >= 1 and _norm(attempts[0]) == right else \
                3 if len(attempts) >= 2 and _norm(attempts[1]) == right else 1
            stars[ref] = s
            review.append({"ref": ref, "stars": s, "answer": key["answer"], "explanation": key.get("explanation", ""),
                           "q": q["q"], "lesson_id": q["lesson_id"], "lesson_title": q["lesson_title"]})
            if s < 4 and q["lesson_id"] not in [w["id"] for w in weak_lessons]:
                weak_lessons.append({"id": q["lesson_id"], "title": q["lesson_title"]})
        avg = round(sum(stars.values()) / len(stars), 2)
        passed = avg >= PASS_AVG_STARS
        tries = e.checkpoints.setdefault(g["id"], [])
        tries.append(CheckpointAttempt(len(tries) + 1, _now(), avg, passed, stars))
        self.store.save_enrollment(e)
        return {"stars": stars, "avg_stars": avg, "passed": passed, "review": review, "review_lessons": weak_lessons,
                "attempt": len(tries)}

    # -- 4c. bài thực hành: người học gõ code, chạy trên sandbox, so kết quả in ra với đáp án mẫu
    def run_exercise(self, enrollment_id: str, lesson_id: str, index, code: str, sandbox: Sandbox) -> dict:
        e, c = self._mine(enrollment_id)
        p = e.lessons.get(lesson_id)
        if p is None or p.content is None or p.status == "locked":
            raise CourseError("Hãy bắt đầu bài học trước khi làm bài thực hành.")
        try:
            i = int(index)
            ex = p.content.exercises[i]
            assert i >= 0
        except (ValueError, IndexError, AssertionError):
            raise CourseError("Không có bài thực hành này.") from None
        if not code.strip() or len(code) > MAX_CODE_CHARS:
            raise CourseError(f"Code rỗng hoặc dài quá {MAX_CODE_CHARS} ký tự.")
        env = c.env
        outline_lesson = c.outline.find_lesson(lesson_id)[2]

        def spec(expected: str) -> ProjectSpec:
            tid = f"{c.id}-ex-{lesson_id}-{i}-{hashlib.sha1(expected.encode()).hexdigest()[:8]}"
            return ProjectSpec(title=ex.get("title", "Bài thực hành"), statement=ex.get("instructions", ""), tests_id=tid,
                               library=c.library, version=c.version, allowed_apis=list(outline_lesson.api_names),
                               tests=[{"id": "out", "name": "Kết quả in ra", "kind": "io", "code": "", "stdin": "",
                                       "expected_stdout": expected, "weight": 1}],
                               environment={"runtime": env.runtime, "packages": list(env.packages)})

        expected = str(ex.get("expected_output") or ex.get("_expected") or "")
        if not expected.strip() and str(ex.get("solution") or "").strip():      # chưa có đáp án in ra: chạy lời giải mẫu để lấy
            ref = sandbox.run(ex["solution"], spec("\u0000"))
            if ref.status == "ok" and ref.tests and ref.tests[0].actual.strip():
                expected = ref.tests[0].actual
                ex["_expected"] = expected
                self.store.save_enrollment(e)
        judged = bool(expected.strip())
        run = sandbox.run(code, spec("\u0000"))                  # luôn lấy stdout thô, tự so sánh ở dưới để chuẩn hóa địa chỉ bộ nhớ
        t = run.tests[0] if run.tests else None
        got = (t.actual if t else run.stdout) or ""
        passed = judged and run.status == "ok" and t is not None and canon_output(got) == canon_output(expected)
        if passed and i not in p.exercises_done:
            p.exercises_done.append(i)
            self.store.save_enrollment(e)
        return {"status": run.status, "passed": passed, "judged": judged,
                "stdout": got,
                "stderr": (t.traceback if t and t.traceback else run.stderr) or "",
                "expected": expected if judged and not passed else "",
                "message": (t.message if t and not t.passed else ""), "log_id": run.log_id,
                "done": sorted(p.exercises_done)}

    # -- 5. mini-project do mentor soạn
    def project(self, enrollment_id: str) -> dict:
        e, c = self._mine(enrollment_id)
        if e.project_status == "locked":
            raise CourseError("Hoàn thành tất cả bài học để mở mini-project.")
        return {**proj.public_view(c), "environment": to_dict(c.env), "status": e.project_status,
                "attempts": [to_dict(a) for a in e.project_attempts]}

    def attachment_file(self, enrollment_id: str, attachment_id: str):
        e, c = self._mine(enrollment_id)
        if e.project_status == "locked":
            raise CourseError("Hoàn thành tất cả bài học để mở mini-project.")
        return _attachment_file(self.store, c, attachment_id)

    def submit_project_file(self, enrollment_id: str, filename: str, text: str, sandbox: Sandbox, writer: FeedbackWriter,
                            hint_level: int = 1) -> dict:
        """Nộp mini-project bằng FILE (làm trên máy mình, không cần gõ trên web). Kiểm tra đuôi file theo ngôn ngữ của khóa."""
        _, c = self._mine(enrollment_id)
        name = (filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1].strip()
        exts = LANG_EXT.get(c.language.strip().lower())
        if not name or (exts and not any(name.lower().endswith(x) for x in exts)):
            raise CourseError("Khóa này nhận file " + ", ".join(sorted(exts or {"mã nguồn"})) + ".")
        if "\x00" in text:
            raise CourseError("File không phải văn bản UTF-8 (có vẻ là file nhị phân).")
        return self.submit_project(enrollment_id, text, sandbox, writer, hint_level, filename=name)

    def submit_project(self, enrollment_id: str, code: str, sandbox: Sandbox, writer: FeedbackWriter,
                       hint_level: int = 1, filename: str = "") -> dict:
        e, c = self._mine(enrollment_id)
        if e.project_status == "locked":
            raise CourseError("Hoàn thành tất cả bài học để mở mini-project.")
        if not code.strip() or len(code) > MAX_CODE_CHARS:
            raise CourseError(f"Code rỗng hoặc dài quá {MAX_CODE_CHARS} ký tự.")
        spec = proj.to_spec(c)
        hidden = {t.id for t in c.mini_project.test_cases if t.hidden}
        weights = {t.id: t.weight for t in c.mini_project.test_cases}

        run = sandbox.run(code, spec)
        for t in run.tests:                           # test ẩn: không để lộ giá trị mong đợi cho người học hay cho LLM
            if t.id in hidden:
                t.expected = t.actual = t.traceback = ""
                t.message = "Test ẩn thất bại" if not t.passed else ""
        run, fb = explain_submission(spec, code, sandbox, writer, self.user.id, hint_level, HintTracker(), run=run)

        total_w = sum(weights.values()) or 1
        got_w = sum(weights.get(t.id, 1) for t in run.tests if t.passed)
        n_pass = sum(1 for t in run.tests if t.passed)
        done = run.status == "ok" and bool(run.tests) and n_pass == len(run.tests) and len(run.tests) >= len(weights)
        e.project_attempts.append(ProjectAttempt(
            n=len(e.project_attempts) + 1, submitted_at=_now(), passed=n_pass, total=len(run.tests),
            score=round(got_w / total_w, 3), log_id=run.log_id, hint_level=hint_level,
            feedback=to_dict(fb) if fb else None, filename=filename))
        if done:
            e.project_status = "completed"
        self.store.save_enrollment(e)
        return {"status": e.project_status, "passed": n_pass, "total": len(run.tests), "score": e.project_attempts[-1].score,
                "tests": [{"id": t.id, "name": t.name, "passed": t.passed,
                           "expected": t.expected, "actual": t.actual, "message": t.message} for t in run.tests],
                "feedback": to_dict(fb) if fb else None, "log_id": run.log_id}
