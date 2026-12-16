"""Mô hình dữ liệu của nền tảng khóa học: hai vai trò tách biệt.

MENTOR  soạn khóa: tài liệu, thư viện, link repo, hướng dẫn môi trường, mini-project + test case.
        AI đề xuất lộ trình, mentor chỉnh sửa, rồi xuất bản => Course.
LEARNER tham gia Course bằng mã; mỗi bài học được AI sinh khi người học BẮT ĐẦU bài đó => Enrollment.
"""
from __future__ import annotations

import enum
import hashlib
import json
from dataclasses import dataclass, field
from typing import Optional

from learning_path import ApiItem, CourseOutline, LearnerProfile, Lesson, LessonOutline


class Role(str, enum.Enum):
    MENTOR = "mentor"
    LEARNER = "learner"


@dataclass
class User:
    id: str
    name: str
    role: Role


# ---------- Mentor cung cấp ----------

MATERIAL_KINDS = ("doc", "library", "repo", "tutorial", "other")


@dataclass
class Material:
    """Tài liệu / thư viện / link repo mentor đưa cho AI làm căn cứ và cho người học tham khảo."""
    id: str
    kind: str                      # doc | library | repo | tutorial | other
    title: str
    url: str = ""
    note: str = ""                 # mentor tóm tắt vì sao cần đọc / đọc phần nào


@dataclass
class EnvSetup:
    """Hướng dẫn dựng môi trường học. Do MENTOR viết (có bản mặc định để sửa), không phải AI bịa."""
    language: str = ""
    runtime: str = ""                                   # vd "Python 3.11"
    packages: list[str] = field(default_factory=list)   # vd ["pandas==2.2.2"]
    install_commands: list[str] = field(default_factory=list)
    verify_command: str = ""                            # lệnh người học chạy để biết môi trường đã đúng
    steps_md: str = ""                                  # hướng dẫn thêm (Markdown)


@dataclass
class TestCase:
    """Một test của mini-project. kind='pytest': `code` là hàm test_*; kind='io': so khớp stdout."""
    __test__ = False               # không phải test của pytest (tránh bị thu thập nhầm)
    id: str
    name: str
    kind: str = "pytest"           # pytest | io
    code: str = ""                 # pytest: định nghĩa hàm test_*, nhận fixture `submission` (module của người học)
    stdin: str = ""                # io
    expected_stdout: str = ""      # io
    description: str = ""          # người học thấy mô tả này, kể cả khi test ẩn
    weight: int = 1
    hidden: bool = False           # ẩn: người học chỉ thấy tên + mô tả, không thấy code


@dataclass
class ProjectFile:
    path: str                      # vd "diem.csv"
    content: str


@dataclass
class Attachment:
    """File mentor tải lên cho mini-project (đề bài PDF/DOCX, tài liệu yêu cầu...). Nội dung nằm trên đĩa, không nằm trong JSON khóa học."""
    id: str
    name: str
    size: int
    role: str = "requirements"     # requirements | other
    stored: str = ""               # tên file trên đĩa (đã làm sạch)


@dataclass
class MiniProject:
    title: str = ""
    statement: str = ""            # đề bài
    starter_code: str = ""
    files: list[ProjectFile] = field(default_factory=list)       # dữ liệu mẫu đi kèm đề
    test_cases: list[TestCase] = field(default_factory=list)
    allowed_apis: list[str] = field(default_factory=list)        # API đề bài dùng => AI lộ trình phải dạy
    reference_solution: str = ""   # NỘI BỘ: không bao giờ gửi cho người học
    estimated_minutes: int = 240
    attachments: list[Attachment] = field(default_factory=list)  # file mentor tải lên cho người học tải về


@dataclass
class ApiContext:
    """Căn cứ (evidence) gọn của một API, lưu từ lúc research để lúc sinh bài không phải research lại."""
    name: str
    kind: str = ""
    signature: str = ""
    excerpts: list[dict] = field(default_factory=list)   # {"source_type","excerpt","url"}
    examples: list[dict] = field(default_factory=list)   # {"path","line","excerpt"}
    source_url: str = ""


@dataclass
class LessonDoc:
    """Nội dung MỘT bài do MENTOR sinh (AI) hoặc soạn tay. Học viên không bao giờ kích hoạt LLM: họ chỉ nhận bản đã có ở đây.
    id "L0" là bài chuẩn bị môi trường (do hệ thống dựng từ EnvSetup, không dùng LLM)."""
    content: Optional[Lesson] = None
    generation: dict = field(default_factory=dict)       # {"source","degraded","warnings","at"}
    edited_by_mentor: bool = False
    updated_at: str = ""

    @property
    def ready(self) -> bool:
        """Học viên chỉ được học khi bài có nội dung và không phải bản dự phòng do LLM lỗi."""
        return self.content is not None and not self.generation.get("degraded")


@dataclass
class PendingLesson:
    """Bài mentor thêm vào khóa ĐÃ xuất bản nhưng chưa công bố: học viên chưa thấy, mentor còn sửa/xóa được."""
    chapter: str                            # id chương (chương có sẵn hoặc chương đang chờ)
    lesson: LessonOutline
    after: str = ""                         # đặt ngay sau bài này (bản cập nhật); rỗng = cuối chương
    created_at: str = ""


@dataclass
class PendingChapter:
    id: str
    title: str
    created_at: str = ""


@dataclass
class Announcement:
    """Thông báo cập nhật khóa gửi tới mọi học viên đang học."""
    id: str
    at: str
    message: str = ""
    lessons: list[dict] = field(default_factory=list)    # {"id","title","tag","revision_of","revision_title","chapter"}
    chapters: list[str] = field(default_factory=list)    # tên chương mới


@dataclass
class Course:
    id: str
    mentor_id: str
    title: str
    library: str
    language: str
    version: str
    level: str = "beginner"                 # trình độ mục tiêu của khóa: beginner | intermediate
    description: str = ""
    target_minutes: int = 840               # tổng thời gian học mục tiêu (gồm cả mini-project)
    repository: str = ""
    status: str = "draft"                   # draft | published
    join_code: str = ""
    materials: list[Material] = field(default_factory=list)
    env: EnvSetup = field(default_factory=EnvSetup)
    mini_project: MiniProject = field(default_factory=MiniProject)
    outline: Optional[CourseOutline] = None
    api_items: list[ApiItem] = field(default_factory=list)
    api_context: dict[str, ApiContext] = field(default_factory=dict)
    research_notes: list[str] = field(default_factory=list)
    lesson_docs: dict[str, LessonDoc] = field(default_factory=dict)   # "L0", "L1"... -> nội dung do mentor duyệt
    env_status: dict = field(default_factory=dict)       # {"state": pending|ready|failed|unavailable, "message", "at"}: hệ thống tự dựng sandbox
    created_at: str = ""
    updated_at: str = ""
    published_at: str = ""
    # Cập nhật sau khi xuất bản: chỉ THÊM bài/chương (bài đã công bố không sửa, không xóa được)
    pending_chapters: list[PendingChapter] = field(default_factory=list)
    pending_lessons: list[PendingLesson] = field(default_factory=list)
    announcements: list[Announcement] = field(default_factory=list)

    def material_urls(self, *kinds: str) -> list[str]:
        return [m.url for m in self.materials if m.url and (not kinds or m.kind in kinds)]


# ---------- Người học ----------

@dataclass
class LessonProgress:
    lesson_id: str
    status: str = "locked"                  # locked | available | in_progress | completed
    content: Optional[Lesson] = None        # None cho tới khi người học bắt đầu bài
    generation: dict = field(default_factory=dict)       # {"source","degraded","warnings","at"}
    stars: dict[str, int] = field(default_factory=dict)  # chỉ số câu quiz -> 1..5 sao
    avg_stars: float = 0.0
    quiz_attempts: int = 0
    weak_apis: list[str] = field(default_factory=list)   # điểm yếu để bài sau ôn lại
    started_at: str = ""
    completed_at: str = ""
    exercises_done: list[int] = field(default_factory=list)   # chỉ số bài thực hành đã chạy đạt trên sandbox


@dataclass
class ProjectAttempt:
    n: int
    submitted_at: str
    passed: int
    total: int
    score: float                            # tổng trọng số test đạt / tổng trọng số
    log_id: str = ""
    hint_level: int = 1
    feedback: Optional[dict] = None
    filename: str = ""                      # tên file người học nộp (nếu nộp bằng file)


@dataclass
class CheckpointAttempt:
    """Một lần làm bài kiểm tra nhỏ (ôn lại một nhóm bài đã học)."""
    n: int
    submitted_at: str
    avg_stars: float
    passed: bool
    stars: dict[str, int] = field(default_factory=dict)  # "L1:0" (bài:chỉ số câu) -> 1..5 sao


@dataclass
class Enrollment:
    id: str
    course_id: str
    learner_id: str
    profile: LearnerProfile
    outline_revision: int
    lessons: dict[str, LessonProgress] = field(default_factory=dict)
    project_status: str = "locked"          # locked | available | completed
    project_attempts: list[ProjectAttempt] = field(default_factory=list)
    joined_at: str = ""
    checkpoints: dict[str, list[CheckpointAttempt]] = field(default_factory=dict)  # "K1" -> các lần làm
    exams: dict[str, dict] = field(default_factory=dict)   # "K1" -> {"attempt", "source": ai|bank, "questions": [...có đáp án...]}
    read_announcements: list[str] = field(default_factory=list)   # id thông báo học viên đã xem


EXAM_MAX_CHAPTERS = 2                       # cứ 1-2 chương thì có 1 bài kiểm tra (không chặn việc học tiếp)
EXAM_MAX_LESSONS = 4                        # nhóm đủ 4 bài thì chốt bài kiểm tra sớm, không đợi đủ 2 chương
CHECKPOINT_QUESTIONS_PER_LESSON = 2
PASS_AVG_STARS = 3.5                        # quiz đạt khi trung bình từ 3,5 sao (giữ nguyên quy tắc cũ)


def tests_fingerprint(course: Course) -> str:
    """Mã định danh bộ test hiện tại; đổi test => đổi mã, sandbox không dùng nhầm cache cũ."""
    mp = course.mini_project
    blob = json.dumps([[t.id, t.kind, t.code, t.stdin, t.expected_stdout, t.weight] for t in mp.test_cases]
                      + [[f.path, f.content] for f in mp.files], ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(blob.encode()).hexdigest()[:10]
