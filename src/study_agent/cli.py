"""CLI điều khiển agent theo hai vai trò. Mọi kết quả in ra JSON; dữ liệu phức tạp truyền bằng file JSON.

  MENTOR  python -m study_agent --store data mentor create --user m1 --title "Pandas cơ bản" --library pandas --language python --version 2.2.2
          ... material | env | project | roadmap | edit | review | publish | dashboard | show
  LEARNER python -m study_agent --store data learner join --user l1 --code ABC123
          ... overview | start | quiz | project | submit | timetable

Cần FIT_API_KEY cho bước AI (roadmap có LLM đặt tên, mentor lesson (sinh bài)). Thêm --mock để chạy không LLM.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from course import (CourseError, CourseStore, EnvSetup, LearnerService, LessonGenerator, MentorService, MiniProject,
                    NotFound, NotReady, Role, User)
from course.serde import from_dict, to_dict
from learning_path import MockWriter
from learning_path.feedback import HttpSandbox, LLMWriter
from learning_path.feedback import MockWriter as MockFeedbackWriter

from .fit_client import make_client
from .roadmap import RoadmapGenerator
from .writer import QwenWriter


# Địa chỉ sandbox: --sandbox-url hoặc biến môi trường SANDBOX_URL (docker compose đặt sẵn http://sandbox:8000)
SANDBOX_URL_ARG = {"default": os.getenv("SANDBOX_URL"), "required": not os.getenv("SANDBOX_URL"),
                   "help": "địa chỉ máy chủ sandbox, vd http://127.0.0.1:8000 (mặc định: biến SANDBOX_URL)"}


def _json(path: str):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _out(obj) -> None:
    print(json.dumps(to_dict(obj), ensure_ascii=False, indent=2))


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="study_agent")
    ap.add_argument("--store", default="data", help="thư mục lưu khóa học và ghi danh")
    ap.add_argument("--mock", action="store_true", help="không gọi LLM (nội dung giữ chỗ)")
    roles = ap.add_subparsers(dest="role", required=True)

    m = roles.add_parser("mentor").add_subparsers(dest="cmd", required=True)
    def mc(name, *args):
        p = m.add_parser(name)
        p.add_argument("--user", required=True)
        for a in args:
            p.add_argument(*a[0], **a[1])
        return p
    cid = (("--course",), {"required": True})
    mc("create", (("--title",), {"required": True}), (("--library",), {"required": True}),
       (("--language",), {"required": True}), (("--version",), {"required": True}),
       (("--level",), {"default": "beginner"}), (("--minutes",), {"type": int, "default": 840}),
       (("--repository",), {"default": ""}), (("--description",), {"default": ""}))
    mc("material", cid, (("--kind",), {"required": True}), (("--title",), {"required": True}),
       (("--url",), {"default": ""}), (("--note",), {"default": ""}))
    mc("env", cid, (("--file",), {"required": True, "help": "JSON EnvSetup"}))
    mc("project", cid, (("--file",), {"required": True, "help": "JSON MiniProject (có test_cases)"}))
    mc("roadmap", cid, (("--overwrite",), {"action": "store_true"}))
    mc("lesson", cid, (("--lesson",), {"required": True, "help": "L0, L1..."}), (("--overwrite",), {"action": "store_true"}))
    mc("edit", cid, (("--ops",), {"required": True, "help": "JSON danh sách thao tác chỉnh lộ trình"}))
    mc("review", cid)
    mc("check-tests", cid, (("--sandbox-url",), SANDBOX_URL_ARG))
    mc("publish", cid)
    mc("dashboard", cid)
    mc("show", cid)
    mc("list")

    l = roles.add_parser("learner").add_subparsers(dest="cmd", required=True)
    def lc(name, *args):
        p = l.add_parser(name)
        p.add_argument("--user", required=True)
        for a in args:
            p.add_argument(*a[0], **a[1])
        return p
    enr = (("--enrollment",), {"required": True})
    lc("join", (("--code",), {"required": True}), (("--level",), {"default": "beginner"}),
       (("--days",), {"type": int, "default": 14}), (("--minutes-per-day",), {"type": int, "default": 60}))
    lc("overview", enr)
    lc("start", enr, (("--lesson",), {"required": True}))
    lc("quiz", enr, (("--lesson",), {"required": True}), (("--answers",), {"required": True, "help": 'JSON {"0":["A"],"1":["B","A"]}'}))
    lc("project", enr)
    lc("submit", enr, (("--code-file",), {"required": True}), (("--sandbox-url",), SANDBOX_URL_ARG),
       (("--hint-level",), {"type": int, "default": 1}))
    lc("timetable", enr, (("--slot",), {"action": "append", "required": True, "help": '"Thứ 3 19:00-21:00"'}))
    return ap


def _lesson_writer(mock: bool):
    return MockWriter() if mock else QwenWriter(make_client())


def _feedback_writer(mock: bool):
    return MockFeedbackWriter() if mock else LLMWriter(make_client().chat)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    a = _parser().parse_args(argv)
    store = CourseStore(a.store)
    try:
        if a.role == "mentor":
            ms = MentorService(store, User(a.user, a.user, Role.MENTOR))
            if a.cmd == "create":
                _out(ms.create_course(a.title, a.library, a.language, a.version, a.level, a.description, a.minutes, a.repository))
            elif a.cmd == "material":
                _out(ms.add_material(a.course, a.kind, a.title, a.url, a.note))
            elif a.cmd == "env":
                _out(ms.set_env(a.course, from_dict(EnvSetup, _json(a.file))))
            elif a.cmd == "project":
                _out(ms.set_mini_project(a.course, from_dict(MiniProject, _json(a.file))))
            elif a.cmd == "roadmap":
                gen = RoadmapGenerator(client=None if a.mock else make_client())
                _out(ms.generate_roadmap(a.course, gen, overwrite=a.overwrite))
            elif a.cmd == "lesson":
                _out(ms.generate_lesson(a.course, a.lesson, LessonGenerator(_lesson_writer(a.mock)), overwrite=a.overwrite))
            elif a.cmd == "edit":
                _out(ms.edit_outline(a.course, _json(a.ops)))
            elif a.cmd == "review":
                _out(ms.review(a.course))
            elif a.cmd == "check-tests":
                _out(ms.validate_tests_against_reference(a.course, HttpSandbox(a.sandbox_url)))
            elif a.cmd == "publish":
                c = ms.publish(a.course)
                print(json.dumps({"status": c.status, "join_code": c.join_code}, ensure_ascii=False))
            elif a.cmd == "dashboard":
                print(json.dumps(ms.dashboard(a.course), ensure_ascii=False, indent=2))
            elif a.cmd == "show":
                _out(ms.get(a.course))
            elif a.cmd == "list":
                print(json.dumps([{"id": c.id, "title": c.title, "status": c.status, "join_code": c.join_code}
                                  for c in ms.list_courses()], ensure_ascii=False, indent=2))
        else:
            ls = LearnerService(store, User(a.user, a.user, Role.LEARNER))
            if a.cmd == "join":
                e = ls.join(a.code, a.level, a.days, a.minutes_per_day)
                print(json.dumps({"enrollment": e.id, "course": e.course_id}, ensure_ascii=False))
            elif a.cmd == "overview":
                print(json.dumps(ls.overview(a.enrollment), ensure_ascii=False, indent=2))
            elif a.cmd == "start":
                print(json.dumps(ls.start_lesson(a.enrollment, a.lesson), ensure_ascii=False, indent=2))
            elif a.cmd == "quiz":
                print(json.dumps(ls.submit_quiz(a.enrollment, a.lesson, _json(a.answers)), ensure_ascii=False, indent=2))
            elif a.cmd == "project":
                print(json.dumps(ls.project(a.enrollment), ensure_ascii=False, indent=2))
            elif a.cmd == "submit":
                code = Path(a.code_file).read_text(encoding="utf-8")
                print(json.dumps(ls.submit_project(a.enrollment, code, HttpSandbox(a.sandbox_url),
                                                   _feedback_writer(a.mock), a.hint_level), ensure_ascii=False, indent=2))
            elif a.cmd == "timetable":
                ls.timetable(a.enrollment, a.slot).display()
    except NotReady as e:
        print(e, file=sys.stderr)
        return 2
    except (CourseError, NotFound, PermissionError, ValueError) as e:
        print(f"Lỗi: {e}", file=sys.stderr)
        return 1
    return 0
