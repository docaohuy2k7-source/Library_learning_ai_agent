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
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Iterable, Optional

from learning_path import (CourseOutline, Issue, Lesson, OutlineEditor, ScheduleScheduler, TimeSlotDetail,
                           UserAvailability, validate_outline)
from learning_path.feedback import FeedbackWriter, HintTracker, RunResult, Sandbox, explain_submission
from learning_path.outline import short_name

from . import project as proj
from .lesson_gen import LessonGenerator
from .models import (MATERIAL_KINDS, PASS_AVG_STARS, Course, EnvSetup, Enrollment, LearnerProfile, LessonProgress,
                     Material, MiniProject, ProjectAttempt, Role, TestCase, User)
from .serde import to_dict
from .store import CourseStore, new_id, new_join_code

MAX_CODE_CHARS = 50_000


class CourseError(ValueError):
    pass


class CourseLocked(CourseError):
    pass


class NotReady(CourseError):
    def __init__(self, issues: list[Issue]):
        super().__init__("Khóa học chưa đủ điều kiện xuất bản:\n" + "\n".join(f"- {i.message}" for i in issues))
        self.issues = issues


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _require(user: User, role: Role) -> None:
    if user.role != role:
        raise PermissionError(f"Chỉ {role.value} mới được thực hiện thao tác này (bạn là {user.role.value}).")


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
            raise CourseLocked("Khóa đã xuất bản nên không sửa cấu trúc được. Hãy nhân bản thành bản nháp mới (duplicate).")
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
        c.env = proj.default_env(c)
        return self._save(c)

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
        c.mini_project = mp
        self._save(c)
        return proj.validate_mini_project(mp)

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
        return self._save(c)

    # -- 7. theo dõi lớp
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


def hide_answers(lesson: Lesson) -> dict:
    """Bản bài học gửi cho người học: bỏ đáp án quiz và lời giải bài tập (đáp án chỉ trả sau khi nộp)."""
    d = to_dict(lesson)
    for q in d.get("quiz", []):
        q.pop("answer", None)
        q.pop("explanation", None)
    for e in d.get("exercises", []):
        e.pop("solution", None)
    return d


class LearnerService:
    def __init__(self, store: CourseStore, user: User, lesson_generator: Optional[LessonGenerator] = None):
        _require(user, Role.LEARNER)
        self.store, self.user, self.gen = store, user, lesson_generator

    # -- truy cập
    def _mine(self, enrollment_id: str) -> tuple[Enrollment, Course]:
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
        lessons = {l.id: LessonProgress(l.id) for l in c.outline.all_lessons()}
        first = c.outline.all_lessons()[0].id
        lessons[first].status = "available"           # chỉ bài đầu mở; KHÔNG có nội dung nào được sinh lúc này
        e = Enrollment(id=new_id(), course_id=c.id, learner_id=self.user.id,
                       profile=LearnerProfile(c.library, c.version, level, days, minutes_per_day),
                       outline_revision=c.outline.revision, lessons=lessons, joined_at=_now())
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
                 "generated": e.lessons[l.id].content is not None} for l in ch.lessons]} for ch in c.outline.chapters],
            "environment": to_dict(c.env),
            "materials": [to_dict(m) for m in c.materials],
            "project": {"status": e.project_status, "title": c.mini_project.title,
                        "attempts": len(e.project_attempts)},
        }

    def timetable(self, enrollment_id: str, slots: Iterable[str]):
        e, c = self._mine(enrollment_id)
        avail = UserAvailability([TimeSlotDetail.parse(s) for s in slots])
        return ScheduleScheduler(avail).generate_timetable(c.outline, planned_days=e.profile.days)

    # -- 3. bài học sinh theo yêu cầu
    def start_lesson(self, enrollment_id: str, lesson_id: str) -> dict:
        """Mở bài. Lần đầu mở một bài, AI sinh nội dung bài đó (và chỉ bài đó); các lần sau dùng lại bản đã sinh."""
        e, c = self._mine(enrollment_id)
        p = e.lessons.get(lesson_id)
        if p is None:
            raise CourseError(f"Không có bài '{lesson_id}'.")
        if p.status == "locked":
            raise CourseError("Bài này chưa mở: hãy đạt quiz của bài trước (trung bình từ 3,5 sao).")
        if p.content is None:
            self._generate(e, c, p)
        elif p.status == "available":
            p.status = "in_progress"
        self.store.save_enrollment(e)
        return {"lesson": hide_answers(p.content), "generation": p.generation, "status": p.status}

    def regenerate_lesson(self, enrollment_id: str, lesson_id: str) -> dict:
        """Sinh lại bài (vd lần đầu LLM lỗi). Không cho sinh lại bài đã hoàn thành."""
        e, c = self._mine(enrollment_id)
        p = e.lessons.get(lesson_id)
        if p is None or p.status in ("locked", "completed"):
            raise CourseError("Chỉ sinh lại được bài đang mở và chưa hoàn thành.")
        self._generate(e, c, p)
        self.store.save_enrollment(e)
        return {"lesson": hide_answers(p.content), "generation": p.generation, "status": p.status}

    def _generate(self, e: Enrollment, c: Course, p: LessonProgress) -> None:
        if self.gen is None:
            raise CourseError("Chưa cấu hình bộ sinh bài học.")
        outline_lesson = c.outline.find_lesson(p.lesson_id)[2]
        p.content, p.generation = self.gen.generate(c, outline_lesson, e)
        p.status = "in_progress"
        p.started_at = p.started_at or _now()
        p.stars, p.avg_stars = {}, 0.0                # nội dung mới => điểm quiz cũ không còn ý nghĩa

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
            order = [l.id for l in c.outline.all_lessons()]
            nxt = order.index(lesson_id) + 1
            if nxt < len(order) and e.lessons[order[nxt]].status == "locked":
                e.lessons[order[nxt]].status = "available"
                unlocked.append(order[nxt])
            if all(x.status == "completed" for x in e.lessons.values()) and e.project_status == "locked":
                e.project_status, project_unlocked = "available", True
        self.store.save_enrollment(e)
        return {"stars": stars, "avg_stars": avg, "passed": passed, "review": review,
                "weak_apis": sorted(set(weak)), "unlocked_lessons": unlocked, "project_unlocked": project_unlocked}

    # -- 5. mini-project do mentor soạn
    def project(self, enrollment_id: str) -> dict:
        e, c = self._mine(enrollment_id)
        if e.project_status == "locked":
            raise CourseError("Hoàn thành tất cả bài học để mở mini-project.")
        return {**proj.public_view(c), "environment": to_dict(c.env), "status": e.project_status,
                "attempts": [to_dict(a) for a in e.project_attempts]}

    def submit_project(self, enrollment_id: str, code: str, sandbox: Sandbox, writer: FeedbackWriter,
                       hint_level: int = 1) -> dict:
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
            feedback=to_dict(fb) if fb else None))
        if done:
            e.project_status = "completed"
        self.store.save_enrollment(e)
        return {"status": e.project_status, "passed": n_pass, "total": len(run.tests), "score": e.project_attempts[-1].score,
                "tests": [{"id": t.id, "name": t.name, "passed": t.passed,
                           "expected": t.expected, "actual": t.actual, "message": t.message} for t in run.tests],
                "feedback": to_dict(fb) if fb else None, "log_id": run.log_id}
