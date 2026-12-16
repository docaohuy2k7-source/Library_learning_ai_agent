"""Máy chủ web cho buổi demo: phục vụ giao diện React (mentor + student) và API JSON nối vào `course/`.

    python -m study_agent.web --store data --port 8080            # mở http://127.0.0.1:8080
    python -m study_agent.web --seed-demo                          # kèm một khóa mẫu đã xuất bản

Không cần database: mọi thứ nằm trong thư mục --store (JSON). Chỉ dùng thư viện chuẩn.

* Đăng nhập thật: mật khẩu băm PBKDF2, cookie phiên HttpOnly. Hai tài khoản demo được tạo sẵn (xem DEMO_USERS).
* Có FIT_API_KEY  -> AI thật (roadmap đặt tên, sinh bài, giải thích lỗi).
  Không có key    -> chế độ OFFLINE: bài học dựng từ mục tiêu/API (nhãn "offline"), không gọi LLM.
* Chấm mini-project qua sandbox ở SANDBOX_URL (xem src/lib-sandbox). Không có sandbox thì nộp bài báo lỗi rõ ràng.
* Roadmap bằng AI cần internet (research GitHub/PyPI). Mất mạng: mentor dùng "Lộ trình trống" và tự thêm chương/bài.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from course import (CourseError, CourseStore, EnvSetup, LearnerService, LessonGenerator, LessonNotGenerated, MentorService,
                    MiniProject, NotFound, NotReady, Role, User)
from course.serde import from_dict, to_dict
from course.service import _norm
from learning_path import ApiItem
from learning_path.feedback import HttpSandbox, LLMWriter
from learning_path.feedback import MockWriter as MockFeedbackWriter

from .fit_client import ApiError, make_client
from .roadmap import RoadmapGenerator
from .writer import QwenWriter

STATIC = Path(__file__).parent / "web_static"
DEMO_USERS = [("mentor@liblearn.demo", "Mentor#2026", "Mentor", Role.MENTOR),
              ("hocvien@liblearn.demo", "HocVien#2026", "Học viên", Role.LEARNER)]
MAX_BODY = 1_000_000
MAX_UPLOAD_BODY = 8_000_000                                   # base64 của file đính kèm tối đa 5 MB
SESSION_TTL = 12 * 3600


class HttpError(Exception):
    def __init__(self, status: int, message: str, **extra):
        super().__init__(message)
        self.status, self.message, self.extra = status, message, extra


# ---------------------------------------------------------------------------------------------
#  Người dùng + phiên đăng nhập
# ---------------------------------------------------------------------------------------------

def _hash(password: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 120_000).hex()


class Users:
    def __init__(self, path: Path):
        self.path, self.lock = path, threading.Lock()
        self.data: dict = json.loads(path.read_text("utf-8")) if path.exists() else {}
        for email, pw, name, role in DEMO_USERS:
            if email not in self.data:
                self.add(email, pw, name, role)

    def add(self, email: str, password: str, name: str, role: Role) -> None:
        salt = secrets.token_bytes(16)
        self.data[email] = {"id": "u" + secrets.token_hex(4), "name": name, "role": role.value,
                            "salt": salt.hex(), "hash": _hash(password, salt)}
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), "utf-8")

    def check(self, email: str, password: str) -> User | None:
        u = self.data.get(email.strip().lower())
        salt = bytes.fromhex(u["salt"]) if u else b"\0" * 16
        ok = hmac.compare_digest(_hash(password, salt), u["hash"] if u else "x")
        return User(u["id"], u["name"], Role(u["role"])) if u and ok else None

    def name_of(self, user_id: str) -> str:
        return next((u["name"] for u in self.data.values() if u["id"] == user_id), user_id)

    def email_of(self, user_id: str) -> str:
        return next((e for e, u in self.data.items() if u["id"] == user_id), "")

    # Tùy chọn giao diện gắn với TÀI KHOẢN (nền sáng/tối), để tải lại trang hay đổi máy vẫn giữ.
    PREFS = {"theme": ("light", "dark")}

    def prefs_of(self, user_id: str) -> dict:
        return dict(next((u.get("prefs") or {} for u in self.data.values() if u["id"] == user_id), {}))

    def set_prefs(self, user_id: str, changes: dict) -> dict:
        with self.lock:
            u = next((u for u in self.data.values() if u["id"] == user_id), None)
            if u is None:
                raise ValueError("Không tìm thấy tài khoản.")
            prefs = dict(u.get("prefs") or {})
            for k, v in changes.items():
                if k in self.PREFS and v in self.PREFS[k]:
                    prefs[k] = v
            u["prefs"] = prefs
            self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), "utf-8")
            return prefs


# ---------------------------------------------------------------------------------------------
#  Bộ sinh bài OFFLINE (khi không có FIT_API_KEY): xác định, không bịa kiến thức ngoài mục tiêu mentor
# ---------------------------------------------------------------------------------------------

class OfflineWriter:
    source = "offline"
    failures: list = []
    fatal = None
    _GENERIC = ["Xóa toàn bộ dữ liệu của chương trình", "Chỉ dùng để cài đặt thư viện",
                "Không có tác dụng gì khi gọi", "Chỉ dùng để in thông báo ra màn hình"]

    def write(self, group, profile, extra="", contexts=None):
        goals = re.findall(r"^- (.+)$", extra.split("\n\n")[0], re.M) if extra.startswith("MỤC TIÊU") else []
        names = [g.name.split(".")[-1] for g in group]
        expl = [f"Bài này giới thiệu: {', '.join(names)}."]
        expl += [f"- {g.name}: {g.summary}" for g in group if g.summary]
        if goals:
            expl += ["", "Sau bài này bạn cần:"] + [f"- {x}" for x in goals]
        expl += ["", "(Nội dung demo offline do hệ thống dựng từ mục tiêu mentor đặt; cấu hình FIT_API_KEY để AI viết bài đầy đủ.)"]
        quiz = []
        for i, g in enumerate(group):
            researched = bool(g.summary and getattr(g, "source_url", ""))      # có căn cứ từ research mới tin summary
            right = g.summary if researched else (goals[i % len(goals)] if goals else (g.summary or f"Dùng {g.name} trong bài này"))
            wrong = [x.summary for x in group if x is not g and x.summary and x.summary != right] \
                + [x for x in goals if x != right] + self._GENERIC
            opts = list(dict.fromkeys([right] + wrong))[:4]
            k = (len(right) + i) % len(opts)
            opts = opts[1:k + 1] + [opts[0]] + opts[k + 1:]
            quiz.append({"q": f"{g.name.split('.')[-1]} dùng để làm gì?", "type": "multiple_choice", "level": min(5, 1 + i),
                         "options": opts, "answer": right, "explanation": f"{g.name}: {right}"})
        quiz.append({"q": f"{names[0]} là một API của thư viện {profile.library}. Đúng hay sai?", "type": "true_false",
                     "level": 1, "options": ["Đúng", "Sai"], "answer": "Đúng", "explanation": "API này nằm trong lộ trình mentor đã duyệt."})
        return {"explanation": "\n".join(expl), "code_example": f"# {', '.join(names)}\n# (ví dụ do AI sinh khi có FIT_API_KEY)\n",
                "quiz": quiz, "exercises": [{"title": f"Thực hành {names[0]}", "level": 1,
                                             "instructions": "Thử gọi API trên dữ liệu nhỏ của bạn và quan sát kết quả.",
                                             "starter_code": "# viết code ở đây\n", "solution": "", "hint": ""}]}


# ---------------------------------------------------------------------------------------------
#  Ứng dụng
# ---------------------------------------------------------------------------------------------

class App:
    def __init__(self, store_dir: str, force_offline: bool = False, sandbox_url: str | None = None):
        self.store = CourseStore(store_dir)
        self.root = self.store.root
        for d in ("submissions", "reviews"):
            (self.root / d).mkdir(exist_ok=True)
        self.users = Users(self.root / "users.json")
        self.sessions: dict[str, tuple[User, float]] = {}
        self.fails: dict[str, list[float]] = defaultdict(list)
        self.locks: dict[str, threading.RLock] = defaultdict(threading.RLock)
        self.sandbox_url = sandbox_url or os.getenv("SANDBOX_URL") or ""
        self.offline = force_offline or not os.environ.get("FIT_API_KEY", "").strip()
        self.client = None if self.offline else make_client()
        self.lesson_writer = OfflineWriter() if self.offline else QwenWriter(self.client)
        self.fb_writer = MockFeedbackWriter() if self.offline else LLMWriter(self.client.chat)
        self.async_env = True                                      # dựng sandbox nền để mentor không phải chờ pip

    # -- phiên
    def login(self, email: str, password: str, role: str, ip: str) -> tuple[str, User]:
        key = f"{ip}|{email.lower()}"
        now = time.time()
        self.fails[key] = [t for t in self.fails[key] if now - t < 30]
        if len(self.fails[key]) >= 5:
            raise HttpError(429, "Bạn nhập sai quá nhiều lần. Hãy thử lại sau vài giây.")
        u = self.users.check(email, password)
        if u is None:
            self.fails[key].append(now)
            raise HttpError(401, "Sai email hoặc mật khẩu.")
        if role and u.role.value != role:
            raise HttpError(403, "Tài khoản này là " + ("học viên" if u.role is Role.LEARNER else "mentor") +
                            ", hãy mở trang " + ("/student" if u.role is Role.LEARNER else "/mentor") + ".")
        token = secrets.token_urlsafe(32)
        self.sessions[token] = (u, now + SESSION_TTL)
        return token, u

    def user_for(self, token: str | None) -> User | None:
        s = self.sessions.get(token or "")
        if s and s[1] > time.time():
            return s[0]
        self.sessions.pop(token or "", None)
        return None

    # -- dịch vụ theo vai trò
    def mentor(self, u: User) -> MentorService:
        return MentorService(self.store, u)

    def learner(self, u: User) -> LearnerService:
        return LearnerService(self.store, u)                       # học viên KHÔNG có bộ sinh bài: chỉ mentor được gọi LLM

    def lesson_generator(self) -> LessonGenerator:
        return LessonGenerator(self.lesson_writer)

    def setup_env(self, u: User, cid: str) -> None:
        """Agent tự dựng môi trường cho khóa (mentor không cấu hình): làm mới EnvSetup + Bài 0, rồi nhờ sandbox dựng đúng phiên bản."""
        with self.locks[cid]:
            ms = MentorService(self.store, u)
            c = ms.reset_env(cid)
            ms.set_env_status(cid, "pending", "Hệ thống đang dựng môi trường chấm bài...")
        lib, ver, lang = c.library, c.version, c.language

        def work():
            try:
                sb = self.sandbox()
                ensure = getattr(sb, "ensure_env", None)
                r = ensure(lib, ver, lang) if ensure else {"state": "unavailable", "message": "Sandbox không hỗ trợ tự dựng môi trường."}
            except HttpError as e:
                r = {"state": "unavailable", "message": e.message}
            except Exception as e:                                 # noqa: BLE001 - sandbox tắt/mất mạng không được làm hỏng khóa
                r = {"state": "failed", "message": f"Không gọi được sandbox ({type(e).__name__})."}
            try:
                with self.locks[cid]:
                    MentorService(self.store, u).set_env_status(cid, str(r.get("state", "failed")), str(r.get("message", "")))
            except Exception:                                      # noqa: BLE001 - khóa bị xóa giữa chừng
                pass
        if self.async_env:
            threading.Thread(target=work, daemon=True).start()
        else:
            work()

    def sandbox(self) -> HttpSandbox:
        if not self.sandbox_url:
            raise HttpError(503, "Chưa cấu hình sandbox (biến SANDBOX_URL). Hãy bật sandbox rồi thử lại.")
        return HttpSandbox(self.sandbox_url, timeout=70)

    def sandbox_alive(self) -> bool:
        if not self.sandbox_url:
            return False
        try:
            with urllib.request.urlopen(self.sandbox_url.rstrip("/") + "/health", timeout=2):
                return True
        except Exception:
            return False

    # -- bài nộp + nhận xét của mentor
    def _sub_path(self, eid: str, n: int) -> Path:
        self.store._path("enrollments", eid)                       # chặn id lạ
        return self.root / "submissions" / f"{eid}-{int(n)}.py"

    def _review_path(self, eid: str, n: int) -> Path:
        self.store._path("enrollments", eid)
        return self.root / "reviews" / f"{eid}-{int(n)}.json"

    def review_of(self, eid: str, n: int) -> dict | None:
        p = self._review_path(eid, n)
        return json.loads(p.read_text("utf-8")) if p.exists() else None

    def submissions(self, course_id: str) -> list[dict]:
        rows = []
        for e in self.store.list_enrollments(course_id=course_id):
            for a in e.project_attempts:
                rv = self.review_of(e.id, a.n)
                rows.append({"enrollment": e.id, "n": a.n, "learner": self.users.name_of(e.learner_id),
                             "email": self.users.email_of(e.learner_id), "at": a.submitted_at, "passed": a.passed,
                             "total": a.total, "score": a.score, "review": rv})
        return sorted(rows, key=lambda r: r["at"], reverse=True)


def seed_demo(app: App) -> str:
    """Khóa mẫu đã xuất bản cho mentor demo, để học viên vào học được ngay cả khi chưa soạn gì."""
    mentor = next(User(u["id"], u["name"], Role.MENTOR) for e, u in app.users.data.items() if e == DEMO_USERS[0][0])
    ms = MentorService(app.store, mentor)
    for c in ms.list_courses():
        if c.title == "Khóa mẫu: pandas groupby":
            return c.join_code or "(bản nháp)"
    c = ms.create_course("Khóa mẫu: pandas groupby", "pandas", "python", "2.2.2", "beginner",
                         "Khóa mẫu dựng sẵn để demo.", 240)
    ms.add_material(c.id, "doc", "pandas User Guide: groupby", "https://pandas.pydata.org/docs/user_guide/groupby.html")
    ms.start_blank_outline(c.id)
    ms.edit_outline(c.id, [
        {"op": "add_chapter", "title": "Chương 1: Nhóm và tổng hợp dữ liệu"},
        {"op": "add_lesson", "chapter": "C1", "title": "groupby: chia nhóm", "api_names": ["DataFrame.groupby"], "minutes": 30,
         "objectives": ["Hiểu groupby chia các dòng thành nhóm theo giá trị một cột", "Chọn cột sau khi nhóm bằng ngoặc vuông"]},
        {"op": "add_lesson", "chapter": "C1", "title": "mean và sum theo nhóm", "api_names": ["GroupBy.mean", "GroupBy.sum"], "minutes": 30,
         "objectives": ["Tính trung bình và tổng cho từng nhóm", "Phân biệt kết quả theo nhóm với kết quả toàn bảng"]}])
    ms.set_mini_project(c.id, from_dict(MiniProject, {
        "title": "Điểm trung bình theo lớp", "estimated_minutes": 60, "allowed_apis": ["DataFrame.groupby", "GroupBy.mean"],
        "statement": "Đọc file diem.csv (cột lop, diem). In ra điểm trung bình của từng lớp theo dạng 'A 7.0' mỗi lớp một dòng, theo thứ tự tên lớp.",
        "starter_code": "import pandas as pd\n\ndf = pd.read_csv('diem.csv')\n# TODO: in điểm trung bình mỗi lớp\n",
        "files": [{"path": "diem.csv", "content": "lop,diem\nA,8\nA,6\nB,9\n"}],
        "reference_solution": "import pandas as pd\ndf = pd.read_csv('diem.csv')\nfor k, v in df.groupby('lop')['diem'].mean().items():\n    print(k, round(float(v), 1))\n",
        "test_cases": [{"id": "t1", "name": "In đúng điểm trung bình từng lớp", "kind": "io", "expected_stdout": "A 7.0\nB 9.0\n",
                       "weight": 1, "description": "Mỗi lớp một dòng: tên lớp và điểm trung bình (1 chữ số thập phân)."}]}))
    ms.set_env(c.id, from_dict(EnvSetup, {"language": "python", "runtime": "Python 3.11", "packages": ["pandas==2.2.2"],
                                           "install_commands": ["pip install pandas==2.2.2"],
                                           "verify_command": "python -c \"import pandas; print(pandas.__version__)\""}))
    gen = app.lesson_generator()
    for lid in ("L1", "L2"):
        ms.generate_lesson(c.id, lid, gen)
    return ms.publish(c.id).join_code


# ---------------------------------------------------------------------------------------------
#  Định tuyến
# ---------------------------------------------------------------------------------------------

ROUTES: list = []


def route(method: str, pattern: str, role: str | None):
    rx = re.compile("^" + re.sub(r"<(\w+)>", r"(?P<\1>[A-Za-z0-9_\-]+)", pattern) + "$")

    def deco(fn):
        ROUTES.append((method, rx, role, fn))
        return fn
    return deco


def _issues(items) -> list:
    return [to_dict(i) for i in items]


def _course_dict(app: App, ms: MentorService, cid: str) -> dict:
    c = ms.get(cid)
    d = to_dict(c)
    d["issues"] = _issues(ms.review(cid))
    d.pop("api_context", None)                                    # nặng, không cần cho giao diện
    d["lesson_docs"] = {k: {"ready": v.ready, "degraded": bool(v.generation.get("degraded")), "edited": v.edited_by_mentor,
                            "source": v.generation.get("source", ""), "updated_at": v.updated_at}
                        for k, v in c.lesson_docs.items()}     # chỉ tóm tắt: nội dung (có đáp án) lấy qua /lessons/<lid>
    return d


# ---- chung
@route("GET", "/api/health", None)
def r_health(app, u, m, body):
    return {"ai": "offline" if app.offline else "llm", "sandbox": app.sandbox_url or None, "sandbox_ok": app.sandbox_alive()}


@route("GET", "/api/me", None)
def r_me(app, u, m, body):
    return {"user": {"name": u.name, "role": u.role.value, "email": app.users.email_of(u.id),
                     "prefs": app.users.prefs_of(u.id)} if u else None}


@route("PUT", "/api/me/prefs", None)
def r_prefs(app, u, m, b):
    if u is None:
        raise HttpError(401, "Hãy đăng nhập.")
    return {"prefs": app.users.set_prefs(u.id, {k: b[k] for k in b if isinstance(b[k], str)})}


# ---- mentor
@route("GET", "/api/mentor/courses", "mentor")
def m_list(app, u, m, body):
    ms = app.mentor(u)
    rows = []
    for c in ms.list_courses():
        lessons = c.outline.all_lessons() if c.outline else []
        rows.append({"id": c.id, "title": c.title, "library": c.library, "version": c.version, "language": c.language,
                     "level": c.level, "description": c.description, "status": c.status, "join_code": c.join_code,
                     "learners": len(app.store.list_enrollments(course_id=c.id)),
                     "lessons": len(lessons),
                     "lessons_ready": sum(1 for l in lessons if c.lesson_docs.get(l.id) and c.lesson_docs[l.id].ready),
                     "created_at": c.created_at, "published_at": c.published_at})
    return sorted(rows, key=lambda r: r["created_at"], reverse=True)


@route("POST", "/api/mentor/courses", "mentor")
def m_create(app, u, m, b):
    c = app.mentor(u).create_course(b.get("title", ""), b.get("library", ""), b.get("language", "python"), b.get("version", ""),
                                    b.get("level", "beginner"), b.get("description", ""), int(b.get("minutes") or 840),
                                    b.get("repository", ""))
    app.setup_env(u, c.id)                                         # agent tự dựng môi trường + Bài 0
    return {"id": c.id}


@route("GET", "/api/mentor/courses/<cid>", "mentor")
def m_get(app, u, m, body):
    return _course_dict(app, app.mentor(u), m["cid"])


@route("POST", "/api/mentor/courses/<cid>/materials", "mentor")
def m_mat_add(app, u, m, b):
    mat = app.mentor(u).add_material(m["cid"], b.get("kind", "doc"), b.get("title", ""), b.get("url", ""), b.get("note", ""))
    return to_dict(mat)


@route("DELETE", "/api/mentor/courses/<cid>/materials/<mid>", "mentor")
def m_mat_del(app, u, m, body):
    app.mentor(u).remove_material(m["cid"], m["mid"])
    return {"ok": True}


@route("POST", "/api/mentor/courses/<cid>/env/setup", "mentor")
def m_env_setup(app, u, m, body):
    """Không có tham số cấu hình: chỉ yêu cầu hệ thống dựng lại môi trường (khi lần trước thất bại / sandbox mới bật)."""
    app.mentor(u).get(m["cid"])
    app.setup_env(u, m["cid"])
    return _course_dict(app, app.mentor(u), m["cid"])


@route("PUT", "/api/mentor/courses/<cid>/project", "mentor")
def m_project(app, u, m, b):
    return {"issues": _issues(app.mentor(u).set_mini_project(m["cid"], from_dict(MiniProject, b)))}


@route("POST", "/api/mentor/courses/<cid>/roadmap", "mentor")
def m_roadmap(app, u, m, b):
    gen = RoadmapGenerator(client=app.client)
    try:
        app.mentor(u).generate_roadmap(m["cid"], gen, overwrite=bool(b.get("overwrite")))
    except (CourseError, PermissionError, NotFound):
        raise
    except Exception as e:                                         # mất mạng, GitHub giới hạn, LLM lỗi...
        raise HttpError(502, f"AI chưa tạo được lộ trình ({type(e).__name__}: {str(e)[:200]}). "
                             "Kiểm tra kết nối internet, hoặc dùng “Lộ trình trống” rồi tự thêm bài.")
    return _course_dict(app, app.mentor(u), m["cid"])


@route("GET", "/api/mentor/courses/<cid>/lessons/<lid>", "mentor")
def m_lesson(app, u, m, body):
    return app.mentor(u).get_lesson(m["cid"], m["lid"])


@route("POST", "/api/mentor/courses/<cid>/lessons/<lid>/generate", "mentor")
def m_lesson_gen(app, u, m, b):
    """Chỉ mentor mới gọi LLM sinh bài: một lần gọi cho đúng một bài, mentor xem/sửa trước khi học viên nhận."""
    try:
        return app.mentor(u).generate_lesson(m["cid"], m["lid"], app.lesson_generator(), overwrite=bool(b.get("overwrite")))
    except (CourseError, PermissionError, NotFound, ValueError):
        raise
    except Exception as e:                                         # LLM lỗi / mất mạng
        raise HttpError(502, f"AI chưa sinh được bài ({type(e).__name__}: {str(e)[:200]}). Thử lại hoặc tự soạn nội dung.")


@route("PUT", "/api/mentor/courses/<cid>/lessons/<lid>", "mentor")
def m_lesson_save(app, u, m, b):
    return app.mentor(u).save_lesson(m["cid"], m["lid"], b)


@route("POST", "/api/mentor/courses/<cid>/project/import-tests", "mentor")
def m_import_tests(app, u, m, b):
    tests = app.mentor(u).import_tests(m["cid"], str(b.get("filename", "")), b.get("content", ""))
    return {"imported": [t.id for t in tests], "course": _course_dict(app, app.mentor(u), m["cid"])}


@route("POST", "/api/mentor/courses/<cid>/project/import-statement", "mentor")
def m_import_statement(app, u, m, b):
    app.mentor(u).import_statement(m["cid"], str(b.get("filename", "")), b.get("content", ""), "append" if b.get("append") else "replace")
    return _course_dict(app, app.mentor(u), m["cid"])


@route("POST", "/api/mentor/courses/<cid>/project/attachments", "mentor")
def m_attach(app, u, m, b):
    try:
        data = base64.b64decode(str(b.get("data", "")), validate=True)
    except (binascii.Error, ValueError):
        raise HttpError(400, "Dữ liệu file không hợp lệ.")
    app.mentor(u).add_attachment(m["cid"], str(b.get("name", "")), data, str(b.get("role", "requirements")))
    return _course_dict(app, app.mentor(u), m["cid"])


@route("DELETE", "/api/mentor/courses/<cid>/project/attachments/<aid>", "mentor")
def m_attach_del(app, u, m, body):
    app.mentor(u).remove_attachment(m["cid"], m["aid"])
    return _course_dict(app, app.mentor(u), m["cid"])


@route("POST", "/api/mentor/courses/<cid>/roadmap/blank", "mentor")
def m_blank(app, u, m, body):
    app.mentor(u).start_blank_outline(m["cid"])
    return _course_dict(app, app.mentor(u), m["cid"])


@route("POST", "/api/mentor/courses/<cid>/outline", "mentor")
def m_ops(app, u, m, b):
    ops = b.get("ops")
    if not isinstance(ops, list) or not ops:
        raise HttpError(400, "Thiếu danh sách thao tác.")
    app.mentor(u).edit_outline(m["cid"], ops)
    return _course_dict(app, app.mentor(u), m["cid"])


@route("POST", "/api/mentor/courses/<cid>/check-tests", "mentor")
def m_check(app, u, m, body):
    return {"issues": _issues(app.mentor(u).validate_tests_against_reference(m["cid"], app.sandbox()))}


@route("POST", "/api/mentor/courses/<cid>/publish", "mentor")
def m_publish(app, u, m, body):
    app.mentor(u).publish(m["cid"])
    return _course_dict(app, app.mentor(u), m["cid"])


@route("POST", "/api/mentor/courses/<cid>/unpublish", "mentor")
def m_unpublish(app, u, m, body):
    app.mentor(u).unpublish(m["cid"])
    return _course_dict(app, app.mentor(u), m["cid"])


@route("POST", "/api/mentor/courses/<cid>/duplicate", "mentor")
def m_dup(app, u, m, body):
    return {"id": app.mentor(u).duplicate(m["cid"]).id}


# ---- cập nhật khóa đã xuất bản: chỉ thêm bài/chương, bản cập nhật của bài cũ, rồi công bố cho học viên
def _lines(v) -> list:
    return [x for x in (v if isinstance(v, list) else str(v or "").split("\n")) if str(x).strip()]


@route("POST", "/api/mentor/courses/<cid>/updates/chapters", "mentor")
def m_up_chapter(app, u, m, b):
    app.mentor(u).add_update_chapter(m["cid"], str(b.get("title", "")))
    return _course_dict(app, app.mentor(u), m["cid"])


@route("DELETE", "/api/mentor/courses/<cid>/updates/chapters/<chid>", "mentor")
def m_up_chapter_rm(app, u, m, b):
    app.mentor(u).remove_pending_chapter(m["cid"], m["chid"])
    return _course_dict(app, app.mentor(u), m["cid"])


@route("POST", "/api/mentor/courses/<cid>/updates/lessons", "mentor")
def m_up_lesson(app, u, m, b):
    lo = app.mentor(u).add_update_lesson(m["cid"], str(b.get("chapter", "")), str(b.get("title", "")),
                                         b.get("minutes", 30), _lines(b.get("api_names")), _lines(b.get("objectives")),
                                         str(b.get("notes", "")), str(b.get("tag", "")))
    return {**_course_dict(app, app.mentor(u), m["cid"]), "created": lo.id}


@route("POST", "/api/mentor/courses/<cid>/updates/revise/<lid>", "mentor")
def m_up_revise(app, u, m, b):
    lo = app.mentor(u).revise_lesson(m["cid"], m["lid"], str(b.get("tag", "")))
    return {**_course_dict(app, app.mentor(u), m["cid"]), "created": lo.id}


@route("PUT", "/api/mentor/courses/<cid>/updates/lessons/<lid>", "mentor")
def m_up_lesson_edit(app, u, m, b):
    data = {k: b[k] for k in ("title", "minutes", "tag", "notes") if k in b}
    data.update({k: _lines(b[k]) for k in ("objectives", "api_names") if k in b})
    app.mentor(u).update_pending_lesson(m["cid"], m["lid"], data)
    return _course_dict(app, app.mentor(u), m["cid"])


@route("DELETE", "/api/mentor/courses/<cid>/updates/lessons/<lid>", "mentor")
def m_up_lesson_rm(app, u, m, b):
    app.mentor(u).remove_pending_lesson(m["cid"], m["lid"])
    return _course_dict(app, app.mentor(u), m["cid"])


@route("POST", "/api/mentor/courses/<cid>/updates/release", "mentor")
def m_up_release(app, u, m, b):
    ann = app.mentor(u).release_updates(m["cid"], str(b.get("message", "")))
    return {**_course_dict(app, app.mentor(u), m["cid"]), "released": to_dict(ann)}


@route("GET", "/api/mentor/courses/<cid>/dashboard", "mentor")
def m_dash(app, u, m, body):
    d = app.mentor(u).dashboard(m["cid"])
    for r in d["learners"]:
        r["name"] = app.users.name_of(r["learner"])
    return d


@route("GET", "/api/mentor/courses/<cid>/submissions", "mentor")
def m_subs(app, u, m, body):
    app.mentor(u).get(m["cid"])                                    # kiểm tra quyền sở hữu
    return app.submissions(m["cid"])


@route("GET", "/api/mentor/courses/<cid>/submissions/<eid>/<n>", "mentor")
def m_sub(app, u, m, body):
    app.mentor(u).get(m["cid"])
    e = app.store.load_enrollment(m["eid"])
    if e.course_id != m["cid"]:
        raise NotFound("Không tìm thấy bài nộp.")
    p = app._sub_path(m["eid"], int(m["n"]))
    return {"code": p.read_text("utf-8") if p.exists() else "", "review": app.review_of(m["eid"], int(m["n"])),
            "attempt": next((to_dict(a) for a in e.project_attempts if a.n == int(m["n"])), None)}


@route("PUT", "/api/mentor/courses/<cid>/submissions/<eid>/<n>", "mentor")
def m_review(app, u, m, b):
    app.mentor(u).get(m["cid"])
    e = app.store.load_enrollment(m["eid"])
    n = int(m["n"])
    if e.course_id != m["cid"] or not any(a.n == n for a in e.project_attempts):
        raise NotFound("Không tìm thấy bài nộp.")
    score, comment, status = b.get("score"), str(b.get("comment", "")).strip(), b.get("status")
    if not isinstance(score, int) or isinstance(score, bool) or not 0 <= score <= 100:
        raise HttpError(400, "Điểm phải là số nguyên từ 0 đến 100.")
    if status not in ("ok", "fix"):
        raise HttpError(400, "Trạng thái phải là ok hoặc fix.")
    if status == "fix" and len(comment) < 10:
        raise HttpError(400, "Khi yêu cầu sửa, hãy ghi nhận xét ít nhất 10 ký tự.")
    rv = {"score": score, "comment": comment[:2000], "status": status, "by": u.name, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    app._review_path(m["eid"], n).write_text(json.dumps(rv, ensure_ascii=False), "utf-8")
    return rv


# ---- học viên
def _enroll_row(app: App, e) -> dict:
    c = app.store.load_course(e.course_id)
    return {"id": e.id, "course": c.title, "library": c.library, "version": c.version, "language": c.language,
            "level": e.profile.level if hasattr(e.profile, "level") else c.level, "description": c.description,
            "lessons": len(e.lessons), "completed": sum(1 for x in e.lessons.values() if x.status == "completed"),
            "project_status": e.project_status,
            "unread": sum(1 for a in c.announcements if a.id not in e.read_announcements)}


@route("GET", "/api/learner/enrollments", "learner")
def l_list(app, u, m, body):
    return [_enroll_row(app, e) for e in app.learner(u).my_enrollments()]


@route("POST", "/api/learner/join", "learner")
def l_join(app, u, m, b):
    e = app.learner(u).join(str(b.get("code", "")), b.get("level", "beginner"), int(b.get("days") or 14),
                            int(b.get("minutes_per_day") or 60))
    return _enroll_row(app, e)


@route("GET", "/api/learner/enrollments/<eid>", "learner")
def l_overview(app, u, m, body):
    return app.learner(u).overview(m["eid"])


@route("POST", "/api/learner/enrollments/<eid>/announcements/read", "learner")
def l_ann_read(app, u, m, body):
    app.learner(u).mark_announcements_read(m["eid"])
    return {"ok": True}


@route("POST", "/api/learner/enrollments/<eid>/lessons/<lid>/start", "learner")
def l_start(app, u, m, body):
    return app.learner(u).start_lesson(m["eid"], m["lid"])


@route("POST", "/api/learner/enrollments/<eid>/lessons/<lid>/check", "learner")
def l_check(app, u, m, b):
    """Kiểm tra MỘT câu để có phản hồi ngay. Đáp án chỉ trả khi đúng hoặc khi người học bỏ qua/hết lượt (reveal)."""
    e, _ = app.learner(u)._mine(m["eid"])
    p = e.lessons.get(m["lid"])
    if p is None or p.content is None:
        raise CourseError("Hãy bắt đầu bài học trước.")
    try:
        q = p.content.quiz[int(b.get("index"))]
    except (TypeError, ValueError, IndexError):
        raise HttpError(400, "Câu hỏi không tồn tại.")
    ok = _norm(b.get("answer", "")) == _norm(q["answer"])
    out = {"correct": ok}
    if ok or b.get("reveal"):
        out.update(answer=q["answer"], explanation=q.get("explanation", ""))
    return out


@route("POST", "/api/learner/enrollments/<eid>/lessons/<lid>/quiz", "learner")
def l_quiz(app, u, m, b):
    answers = b.get("answers")
    if not isinstance(answers, dict):
        raise HttpError(400, "Thiếu answers.")
    return app.learner(u).submit_quiz(m["eid"], m["lid"], answers)


@route("POST", "/api/learner/enrollments/<eid>/lessons/<lid>/exercises/<idx>/run", "learner")
def l_ex_run(app, u, m, b):
    """Chạy code người học gõ cho một bài thực hành trên sandbox, trả stdout/lỗi và đạt hay chưa."""
    code = b.get("code", "")
    if not isinstance(code, str):
        raise HttpError(400, "Thiếu code.")
    return app.learner(u).run_exercise(m["eid"], m["lid"], m["idx"], code, app.sandbox())


@route("GET", "/api/learner/enrollments/<eid>/checkpoints/<cid>", "learner")
def l_cp(app, u, m, body):
    return app.learner(u).checkpoint(m["eid"], m["cid"])


@route("POST", "/api/learner/enrollments/<eid>/checkpoints/<cid>/check", "learner")
def l_cp_check(app, u, m, b):
    return app.learner(u).check_checkpoint_answer(m["eid"], m["cid"], str(b.get("ref", "")), str(b.get("answer", "")),
                                                  bool(b.get("reveal")))


@route("POST", "/api/learner/enrollments/<eid>/checkpoints/<cid>/submit", "learner")
def l_cp_submit(app, u, m, b):
    answers = b.get("answers")
    if not isinstance(answers, dict):
        raise HttpError(400, "Thiếu answers.")
    return app.learner(u).submit_checkpoint(m["eid"], m["cid"], answers)


@route("GET", "/api/learner/enrollments/<eid>/project", "learner")
def l_project(app, u, m, body):
    d = app.learner(u).project(m["eid"])
    for a in d["attempts"]:
        a["review"] = app.review_of(m["eid"], a["n"])
    return d


@route("POST", "/api/learner/enrollments/<eid>/submit-file", "learner")
def l_submit_file(app, u, m, b):
    """Nộp mini-project bằng file làm trên máy (không bắt buộc gõ trên web)."""
    text = b.get("content", "")
    if not isinstance(text, str):
        raise HttpError(400, "Thiếu nội dung file.")
    res = app.learner(u).submit_project_file(m["eid"], str(b.get("filename", "")), text, app.sandbox(), app.fb_writer,
                                             int(b.get("hint_level") or 1))
    n = len(app.store.load_enrollment(m["eid"]).project_attempts)
    app._sub_path(m["eid"], n).write_text(text, "utf-8")
    if app.offline:
        res["feedback"] = None
        e = app.store.load_enrollment(m["eid"])
        e.project_attempts[-1].feedback = None
        app.store.save_enrollment(e)
    res["attempt"] = n
    return res


@route("POST", "/api/learner/enrollments/<eid>/submit", "learner")
def l_submit(app, u, m, b):
    code = b.get("code", "")
    if not isinstance(code, str):
        raise HttpError(400, "Thiếu code.")
    sb = app.sandbox()
    res = app.learner(u).submit_project(m["eid"], code, sb, app.fb_writer, int(b.get("hint_level") or 1))
    n = len(app.store.load_enrollment(m["eid"]).project_attempts)
    app._sub_path(m["eid"], n).write_text(code, "utf-8")
    if app.offline:
        res["feedback"] = None                                     # bản giữ chỗ của MockWriter không có giá trị với người học
        e = app.store.load_enrollment(m["eid"])
        e.project_attempts[-1].feedback = None
        app.store.save_enrollment(e)
    res["attempt"] = n
    return res


# ---------------------------------------------------------------------------------------------
#  HTTP
# ---------------------------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    app: App
    server_version = "LibLearn"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if os.getenv("LIBLEARN_LOG"):
            sys.stderr.write("[web] " + fmt % args + "\n")

    # -- tiện ích
    def _send(self, status: int, data: bytes, ctype: str, headers: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status: int, obj, headers: dict | None = None):
        self._send(status, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8", headers)

    def _token(self, role: str) -> str | None:
        """Mỗi vai trò một cookie riêng (ll_mentor / ll_learner): mentor và học viên đăng nhập cùng lúc trong CÙNG một trình duyệt được."""
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == f"ll_{role}":
                return v
        return None

    def _body(self, limit: int = MAX_BODY) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            self.rfile.read(min(n, 10_000_000))
            raise HttpError(413, "Dữ liệu gửi lên quá lớn.")
        raw = self.rfile.read(n) if n else b""
        if not raw:
            return {}
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            raise HttpError(415, "Chỉ nhận JSON.")                 # form chéo trang không gửi được JSON => chống CSRF
        try:
            d = json.loads(raw)
        except ValueError:
            raise HttpError(400, "JSON không hợp lệ.")
        if not isinstance(d, dict):
            raise HttpError(400, "Cần một đối tượng JSON.")
        return d

    # -- phương thức
    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _dispatch(self, method: str):
        path = self.path.split("?", 1)[0]
        try:
            if path.startswith("/api/"):
                return self._api(method, path)
            if method != "GET":
                raise HttpError(405, "Không hỗ trợ.")
            return self._static(path)
        except HttpError as e:
            self._json(e.status, {"error": e.message, **e.extra})
        except LessonNotGenerated as e:
            self._json(409, {"error": str(e), "code": "lesson_not_generated"})
        except NotReady as e:
            self._json(409, {"error": "Chưa đủ điều kiện xuất bản: " + "; ".join(i.message for i in e.issues),
                             "issues": _issues(e.issues)})
        except PermissionError as e:
            self._json(403, {"error": str(e)})
        except NotFound as e:
            self._json(404, {"error": str(e)})
        except (CourseError, ValueError, KeyError, TypeError) as e:
            self._json(400, {"error": str(e)})
        except ApiError as e:
            self._json(502, {"error": f"Dịch vụ AI lỗi: {e}"})
        except OSError as e:                                       # sandbox không với tới được...
            self._json(502, {"error": f"Không kết nối được dịch vụ cần thiết: {e}"})
        except Exception as e:                                     # noqa: BLE001 - không để server chết vì một request
            sys.stderr.write(f"[web] lỗi: {type(e).__name__}: {e}\n")
            self._json(500, {"error": f"Lỗi máy chủ: {type(e).__name__}"})

    def _static(self, path: str):
        """Phục vụ giao diện React đã build (web_static/): /mentor/... và /student/... trả về trang SPA tương ứng
        (React Router lo phần còn lại), /assets/... là file JS/CSS có hash."""
        if path in ("/", "/index.html"):
            html = ('<!doctype html><meta charset="utf-8"><title>LibLearn</title><body style="font:16px system-ui;max-width:480px;'
                    'margin:12vh auto;padding:0 20px"><h1>LibLearn demo</h1><p><a href="/mentor">Trang Mentor</a> · '
                    '<a href="/student">Trang Học viên</a></p>')
            return self._send(200, html.encode(), "text/html; charset=utf-8")
        legacy = {"/mentor.html": "/mentor", "/student.html": "/student"}
        if path in legacy:                                          # link cũ vẫn dùng được
            return self._send(302, b"", "text/plain", {"Location": legacy[path]})
        for role in ("mentor", "student"):
            if path == f"/{role}" or path.startswith(f"/{role}/"):
                f = STATIC / f"{role}.html"
                if not f.is_file():
                    raise HttpError(503, "Chưa build giao diện: chạy `npm install && npm run build` trong src/frontend.")
                return self._send(200, f.read_bytes(), "text/html; charset=utf-8")
        if path.startswith("/assets/"):
            f = (STATIC / path.lstrip("/")).resolve()
            if (STATIC / "assets").resolve() in f.parents and f.is_file():
                ct = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
                return self._send(200, f.read_bytes(), ct + ("; charset=utf-8" if f.suffix in (".js", ".css", ".svg") else ""),
                                  {"Cache-Control": "public, max-age=31536000, immutable"})
        raise HttpError(404, "Không tìm thấy trang.")

    def _api(self, method: str, path: str):
        app = self.app
        query = urllib.parse.parse_qs(self.path.partition("?")[2])
        if method == "POST" and path == "/api/login":
            b = self._body()
            role = str(b.get("role", ""))
            if role not in ("mentor", "learner"):
                raise HttpError(400, "Thiếu vai trò (mentor hoặc learner).")
            token, u = app.login(str(b.get("email", "")), str(b.get("password", "")), role, self.client_address[0])
            return self._json(200, {"user": {"name": u.name, "role": u.role.value, "email": str(b.get("email", "")).lower(),
                                              "prefs": app.users.prefs_of(u.id)}},
                              {"Set-Cookie": f"ll_{role}={token}; HttpOnly; SameSite=Lax; Path=/; Max-Age={SESSION_TTL}"})
        if method == "POST" and path == "/api/logout":
            role = str(self._body().get("role", ""))
            if role in ("mentor", "learner"):
                app.sessions.pop(self._token(role) or "", None)
                return self._json(200, {"ok": True}, {"Set-Cookie": f"ll_{role}=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0"})
            raise HttpError(400, "Thiếu vai trò.")
        want = "mentor" if path.startswith("/api/mentor/") else "learner" if path.startswith("/api/learner/") else (query.get("role") or [""])[0]
        user = app.user_for(self._token(want)) if want in ("mentor", "learner") else None
        dl = re.fullmatch(r"/api/(mentor/courses|learner/enrollments)/([A-Za-z0-9]+)/project/attachments/([A-Za-z0-9]+)", path)
        if method == "GET" and dl:                                 # tải file đính kèm: trả nhị phân, có kiểm quyền
            if user is None or user.role.value != want:
                raise HttpError(401 if user is None else 403, "Hãy đăng nhập đúng vai trò.")
            svc = app.mentor(user) if want == "mentor" else app.learner(user)
            att, path_on_disk = svc.attachment_file(dl.group(2), dl.group(3))
            name = urllib.parse.quote(att.name)
            return self._send(200, path_on_disk.read_bytes(), "application/octet-stream",
                              {"Content-Disposition": f"attachment; filename*=UTF-8''{name}"})
        for meth, rx, role, fn in ROUTES:
            mt = rx.match(path)
            if meth == method and mt:
                if role and (user is None):
                    raise HttpError(401, "Hãy đăng nhập.")
                if role and user.role.value != role:
                    raise HttpError(403, "Tài khoản không có quyền với chức năng này.")
                body = self._body(MAX_UPLOAD_BODY if path.endswith("/project/attachments") else MAX_BODY) if method in ("POST", "PUT") else {}
                key = mt.groupdict().get("eid") or mt.groupdict().get("cid") or "-"
                with app.locks[key]:
                    return self._json(200, fn(app, user, mt.groupdict(), body))
        raise HttpError(404, "API không tồn tại.")


def make_server(app: App, host: str, port: int) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": app})
    srv = ThreadingHTTPServer((host, port), handler)
    srv.daemon_threads = True
    return srv


def load_env_file() -> str | None:
    """Nạp file .env (KEY=VALUE) để khỏi gõ biến môi trường bằng tay. Tìm ở thư mục đang đứng, src/, rồi thư mục gốc project.
    Biến đã đặt sẵn trong môi trường thì được giữ nguyên (không bị .env ghi đè)."""
    for d in (Path.cwd(), Path(__file__).resolve().parents[1], Path(__file__).resolve().parents[2]):
        f = d / ".env"
        if not f.is_file():
            continue
        for line in f.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k, v = k.strip().removeprefix("export ").strip(), v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            elif " #" in v:
                v = v.split(" #", 1)[0].rstrip()
            if v:
                os.environ.setdefault(k, v)
        return str(f)
    return None


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    envfile = load_env_file()
    ap = argparse.ArgumentParser(prog="study_agent.web")
    ap.add_argument("--store", default=os.getenv("LIBLEARN_STORE", "data"))
    ap.add_argument("--host", default=os.getenv("WEB_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.getenv("WEB_PORT", "8080")))
    ap.add_argument("--sandbox-url", default=os.getenv("SANDBOX_URL"))
    ap.add_argument("--offline", action="store_true", help="không gọi LLM dù có FIT_API_KEY")
    ap.add_argument("--seed-demo", action="store_true", default=os.getenv("SEED_DEMO") == "1",
                    help="tạo sẵn khóa mẫu đã xuất bản")
    a = ap.parse_args(argv)
    app = App(a.store, a.offline, a.sandbox_url)
    code = seed_demo(app) if a.seed_demo else ""
    srv = make_server(app, a.host, a.port)
    print(f"[web] http://{a.host}:{a.port}  (Mentor: /mentor | Học viên: /student)")
    print(f"[web] .env: {envfile or 'không thấy file .env'}")
    print(f"[web] AI: {'OFFLINE (chưa có FIT_API_KEY)' if app.offline else 'LLM thật'} | sandbox: {app.sandbox_url or 'CHƯA cấu hình'}")
    print("[web] Tài khoản: " + " | ".join(f"{e} / {p}" for e, p, _, _ in DEMO_USERS))
    if code:
        print(f"[web] Khóa mẫu đã xuất bản, mã tham gia: {code}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[web] dừng.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
