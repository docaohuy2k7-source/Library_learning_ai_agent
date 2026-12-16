"""Phần agent: writer sinh theo bài, adapter, lịch học, CLI. Chạy offline."""
import json

import pytest

from course import CourseStore, LearnerService, LessonGenerator, LessonNotGenerated, MentorService, Role, User
from learning_path import ApiItem, LearnerProfile, ScheduleScheduler, TimeSlotDetail, UserAvailability, build_outline
from library_research import ApiRecord, Evidence
from study_agent import cli
from study_agent.adapter import to_api_contexts
from study_agent.fit_client import ApiError
from study_agent.roadmap import RoadmapGenerator
from study_agent.writer import QwenWriter
from test_course_flow import LEARNER, MENTOR, StubResearcher, project

GOOD = json.dumps({
    "explanation": "read_csv đọc file CSV.", "code_example": "pd.read_csv('a.csv')",
    "quiz": [{"q": f"Câu {i}?", "answer": "A", "options": ["A", "B"], "level": 1 + i % 5} for i in range(3)],
    "exercises": [{"title": "t", "level": 1, "instructions": "đọc file", "starter_code": "", "solution": "x"}]})


class FakeClient:
    def __init__(self, replies):
        self.replies, self.prompts = list(replies), []

    def chat(self, prompt, temperature=0.2):
        self.prompts.append(prompt)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


ITEM = ApiItem("pandas.read_csv", "Đọc CSV", "Loading", 1)
PROFILE = LearnerProfile("pandas", "2.2.2", "beginner")
CTX = {"pandas.read_csv": {"name": "pandas.read_csv", "kind": "function", "signature": "read_csv(path)",
                           "excerpts": [{"source_type": "official_docs", "excerpt": "Đọc CSV vào DataFrame.", "url": "u"}],
                           "examples": [{"path": "ex.py", "line": 3, "excerpt": "pd.read_csv('x')"}]}}


def test_writer_uses_stored_evidence_and_extra_context():
    c = FakeClient([GOOD] * 4)                                 # 4 lần gọi ngắn: giải thích, code, quiz, bài tập
    out = QwenWriter(c, quiz_count=1, exercise_count=1, log=lambda m: None).write([ITEM], PROFILE, "GHI CHÚ CỦA MENTOR: nhấn mạnh sep", CTX)
    p = c.prompts[0]
    assert "Đọc CSV vào DataFrame." in p and "pd.read_csv('x')" in p and "nhấn mạnh sep" in p
    assert out["quiz"] and out["exercises"]


def test_writer_failure_is_per_call_not_latched():
    w = QwenWriter(FakeClient([ApiError("HTTP 401", fatal=True)] + [GOOD] * 4), quiz_count=1, exercise_count=1)
    bad = w.write([ITEM], PROFILE, "", CTX)
    assert w.fatal and bad["quiz"] == [] and len(w.failures) == 1
    ok = w.write([ITEM], PROFILE, "", CTX)                    # lần sau vẫn thử lại
    assert w.fatal is None and ok["quiz"]


def test_degraded_lesson_is_not_delivered_until_mentor_regenerates(tmp_path):
    store = CourseStore(tmp_path)
    m = MentorService(store, MENTOR)
    c = m.create_course("Pandas", "pandas", "Python", "2.2.2", target_minutes=600)
    m.add_material(c.id, "doc", "Docs", "https://pandas.pydata.org/docs/")
    m.set_mini_project(c.id, project())
    m.generate_roadmap(c.id, RoadmapGenerator(researcher=StubResearcher()))
    pub = m.publish(c.id)
    client = FakeClient([ApiError("HTTP 503", code=503)] * 2 + [GOOD] * 20)   # quá tải: writer chỉ thử thêm 1 lần
    gen = LessonGenerator(QwenWriter(client, retries=2, quiz_count=1, exercise_count=1, log=lambda m: None))
    lid = store.load_course(c.id).outline.all_lessons()[0].id
    shown = m.generate_lesson(c.id, lid, gen)                  # LLM lỗi: mentor thấy bản dự phòng, học viên chưa nhận được gì
    assert shown["doc"]["generation"]["degraded"] and not shown["ready"]
    ln = LearnerService(store, LEARNER)
    e = ln.join(pub.join_code)
    with pytest.raises(LessonNotGenerated):
        ln.start_lesson(e.id, lid)
    ok = m.generate_lesson(c.id, lid, gen)                     # thử lại (bản dự phòng chưa duyệt nên không cần overwrite)
    assert ok["ready"] and ok["doc"]["content"]["quiz"]
    assert ln.start_lesson(e.id, lid)["lesson"]["quiz"]


def test_adapter_builds_compact_context():
    rec = ApiRecord(module="pandas", name="read_csv", qualified_name="pandas.read_csv", signature="read_csv(p)",
                    doc_url="https://d/x", evidence=[Evidence("declaration", "def read_csv"), Evidence("official_docs", "Đọc", "u"),
                                                     Evidence("official_docs", "Đọc", "u")],
                    examples=[Evidence("usage_example", "pd.read_csv()", source_path="a.py", line=2)])
    ctx = to_api_contexts([rec])["pandas.read_csv"]
    assert [e["excerpt"] for e in ctx.excerpts] == ["Đọc"]      # bỏ declaration, bỏ trùng
    assert ctx.examples[0]["path"] == "a.py" and ctx.source_url == "https://d/x"


def test_timetable_splits_long_lessons_and_warns():
    items = [ApiItem("p.a", "A", "T1", 1), ApiItem("p.b", "B", "T2", 1)]
    o = build_outline(items, "beginner", 300)
    for l in o.all_lessons():
        l.minutes = 90
    o.project_minutes = 0
    slots = UserAvailability([TimeSlotDetail.parse("Thứ 3 19:00-20:00"), TimeSlotDetail.parse("Thứ 5,Tối,19:00,20:00")])
    t = ScheduleScheduler(slots).generate_timetable(o, planned_days=3)
    assert sum(s.duration_minutes for s in t.sessions) == 180
    assert t.sessions[0].part == "1/2" and t.sessions[0].time_slot == "19:00 - 20:00"
    assert t.sessions[1].day == "Thứ 5" and t.sessions[1].time_slot == "19:00 - 19:30"
    assert any("ngày" in w for w in t.warnings)                # xong sau tuần 2 > 3 ngày dự định
    assert ScheduleScheduler(UserAvailability([])).generate_timetable(o).warnings


def test_cli_mentor_to_learner_flow(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "RoadmapGenerator", lambda client=None: RoadmapGenerator(researcher=StubResearcher()))
    mp = tmp_path / "mp.json"
    from course.serde import to_dict
    mp.write_text(json.dumps(to_dict(project())), encoding="utf-8")
    base = ["--store", str(tmp_path / "d"), "--mock"]

    def run(*a):
        assert cli.main(base + list(a)) == 0, capsys.readouterr().err
        return capsys.readouterr().out

    cid = json.loads(run("mentor", "create", "--user", "m1", "--title", "Pandas", "--library", "pandas",
                         "--language", "python", "--version", "2.2.2", "--minutes", "600"))["id"]
    run("mentor", "project", "--user", "m1", "--course", cid, "--file", str(mp))
    run("mentor", "roadmap", "--user", "m1", "--course", cid)
    run("mentor", "lesson", "--user", "m1", "--course", cid, "--lesson", "L1")
    code = json.loads(run("mentor", "publish", "--user", "m1", "--course", cid))["join_code"]
    eid = json.loads(run("learner", "join", "--user", "l1", "--code", code))["enrollment"]
    first = json.loads(run("learner", "overview", "--user", "l1", "--enrollment", eid))["chapters"][0]["lessons"][0]["id"]
    assert json.loads(run("learner", "start", "--user", "l1", "--enrollment", eid, "--lesson", first))["lesson"]["quiz"]
    assert cli.main(base + ["mentor", "show", "--user", "l1", "--course", cid]) == 1   # không phải khóa của user này => bị chặn
