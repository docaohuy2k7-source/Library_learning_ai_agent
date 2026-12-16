"""End-to-end, offline: mentor authors -> AI roadmap -> mentor edits -> publish -> learner joins ->
lessons are generated ONLY by the mentor; learners just receive them."""
import pytest

from course import (CourseError, CourseLocked, CourseStore, EnvSetup, LearnerService, LessonGenerator, LessonNotGenerated,
                    MentorService, MiniProject, NotReady, ProjectFile, Role, TestCase, User)
from learning_path import MockWriter
from learning_path.feedback import MockWriter as FeedbackMock, RunResult
from library_research import ApiRecord, Evidence, SourceSet, ResearchResult
from study_agent.roadmap import RoadmapGenerator, apply_enrichment, github_repo

MENTOR = User("m1", "Mentor", Role.MENTOR)
LEARNER = User("l1", "Learner", Role.LEARNER)


def rec(name, purpose, stage="beginner", parent="", prereq=(), importance=4):
    mod, short = name.rsplit(".", 1)
    return ApiRecord(module=mod, name=short, qualified_name=name, kind="function", purpose=purpose, stage=stage,
                     parent=parent or mod, prerequisites=list(prereq), importance=importance,
                     evidence=[Evidence("official_docs", purpose, "https://pandas.pydata.org/docs/x")])


class StubResearcher:
    def __init__(self):
        self.calls = []

    def research(self, library, language, **kw):
        self.calls.append(kw)
        recs = [rec("pandas.read_csv", "Đọc CSV"), rec("pandas.DataFrame", "Bảng"),
                rec("pandas.groupby", "Gom nhóm", "intermediate", prereq=["DataFrame"]),
                rec("pandas.merge", "Nối bảng", "advanced", importance=1)]
        return ResearchResult(recs, [], SourceSet("pandas", "python", commit="abc", version="2.2.2"), status="verified")


class CountingWriter(MockWriter):
    def __init__(self):
        self.calls = []

    def write(self, group, profile, extra="", contexts=None):
        self.calls.append(([g.name for g in group], profile.level, extra))
        self.contexts_seen = contexts
        out = super().write(group, profile, extra)
        out["quiz"] = [{"q": f"{g.name.split('.')[-1]} làm gì?", "answer": "A", "options": ["A", "B"], "level": 1,
                        "explanation": "vì A"} for g in group]
        return out


class FakeSandbox:
    def __init__(self, pass_ids):
        self.pass_ids, self.last_spec = set(pass_ids), None

    def run(self, code, spec, timeout_s=30):
        self.last_spec = spec
        return RunResult.from_dict({"status": "ok", "log_id": "run1", "tests": [
            {"id": t["id"], "name": t["name"], "passed": t["id"] in self.pass_ids, "expected": "SECRET", "actual": "x"}
            for t in spec.tests]})


def project():
    return MiniProject(
        title="Điểm lớp", statement="Tính điểm TB theo lớp", starter_code="import pandas as pd\n",
        files=[ProjectFile("diem.csv", "lop,diem\nA,8\n")], allowed_apis=["pandas.read_csv"],
        reference_solution="print(1)", test_cases=[
            TestCase("t1", "Đọc CSV", code="def test_read(submission):\n    assert True\n", weight=1),
            TestCase("t2", "Ẩn", code="def test_h(submission):\n    assert True\n", weight=2, hidden=True)])


@pytest.fixture
def env(tmp_path):
    store = CourseStore(tmp_path)
    m = MentorService(store, MENTOR)
    c = m.create_course("Pandas cơ bản", "pandas", "Python", "2.2.2", target_minutes=600)
    m.add_material(c.id, "doc", "Tài liệu", "https://pandas.pydata.org/docs/")
    m.add_material(c.id, "repo", "Repo", "https://github.com/pandas-dev/pandas")
    m.set_mini_project(c.id, project())
    return store, m, c.id


def publish(m, cid):
    gen = RoadmapGenerator(researcher=StubResearcher())
    m.generate_roadmap(cid, gen)
    return m.publish(cid)


def generate_all(store, m, cid, writer=None):
    """Mentor sinh nội dung mọi bài (học viên không làm được việc này)."""
    gen = LessonGenerator(writer or CountingWriter())
    for l in store.load_course(cid).outline.all_lessons():
        m.generate_lesson(cid, l.id, gen)


def test_mentor_materials_drive_research(env):
    _, m, cid = env
    stub = StubResearcher()
    m.generate_roadmap(cid, RoadmapGenerator(researcher=stub))
    kw = stub.calls[0]
    assert kw["repository"] == "pandas-dev/pandas"
    assert kw["official_doc_urls"] == ("https://pandas.pydata.org/docs/",)
    assert kw["trusted_doc_hosts"] == ("pandas.pydata.org",)
    assert kw["include"] == ("pandas.read_csv",)               # API của mini-project được ghim


def test_roadmap_has_no_lesson_content(env):
    store, m, cid = env
    m.generate_roadmap(cid, RoadmapGenerator(researcher=StubResearcher()))
    c = store.load_course(cid)
    assert c.outline.all_lessons() and all(l.objectives for l in c.outline.all_lessons())
    assert not hasattr(c.outline.all_lessons()[0], "quiz")     # chỉ có khung, không có nội dung


def test_publish_blocked_until_ready(env):
    _, m, cid = env
    with pytest.raises(NotReady) as e:                          # chưa có lộ trình
        m.publish(cid)
    assert any(i.code == "outline_empty" for i in e.value.issues)
    m.generate_roadmap(cid, RoadmapGenerator(researcher=StubResearcher()))
    # xóa bài dạy API mini-project => phải bị chặn
    c = m.get(cid)
    lid = next(l.id for l in c.outline.all_lessons() if "pandas.read_csv" in l.api_names)
    m.edit_outline(cid, [{"op": "update_lesson", "id": lid, "api_names": []}])
    with pytest.raises(NotReady) as e:
        m.publish(cid)
    assert any(i.code == "project_api_uncovered" for i in e.value.issues)


def test_edit_is_atomic_and_flags_edited(env):
    store, m, cid = env
    m.generate_roadmap(cid, RoadmapGenerator(researcher=StubResearcher()))
    before = store.load_course(cid).outline
    with pytest.raises(Exception):
        m.edit_outline(cid, [{"op": "rename_lesson", "id": "L1", "title": "Mới"}, {"op": "remove_lesson", "id": "NOPE"}])
    assert store.load_course(cid).outline.revision == before.revision      # không áp dụng một nửa
    m.edit_outline(cid, [{"op": "rename_lesson", "id": "L1", "title": "Mới"}])
    o = store.load_course(cid).outline
    assert o.edited_by_mentor and o.find_lesson("L1")[2].title == "Mới" and o.find_lesson("L1")[2].origin == "mentor"
    with pytest.raises(CourseError):                                         # không ghi đè chỉnh sửa khi chưa xác nhận
        m.generate_roadmap(cid, RoadmapGenerator(researcher=StubResearcher()))


def test_published_course_is_locked_but_materials_editable(env):
    _, m, cid = env
    c = publish(m, cid)
    assert c.status == "published" and len(c.join_code) == 6
    with pytest.raises(CourseLocked):
        m.edit_outline(cid, [{"op": "rename_lesson", "id": "L1", "title": "x"}])
    with pytest.raises(CourseLocked):
        m.set_mini_project(cid, project())
    m.add_material(cid, "tutorial", "Bài viết", "https://example.com/t")
    m.set_env(cid, EnvSetup(install_commands=["pip install pandas==2.2.2"], packages=["pandas==2.2.2"]))
    assert m.duplicate(cid).status == "draft"


def test_roles_are_separated(env):
    store, m, cid = env
    publish(m, cid)
    with pytest.raises(PermissionError):
        MentorService(store, LEARNER)
    with pytest.raises(PermissionError):
        LearnerService(store, MENTOR)
    with pytest.raises(PermissionError):
        MentorService(store, User("m2", "Other", Role.MENTOR)).get(cid)
    with pytest.raises(CourseError):                            # khóa nháp không tham gia được
        m2 = MentorService(store, MENTOR)
        d = m2.duplicate(cid)
        LearnerService(store, LEARNER).join(d.join_code or "XXXXXX")


def test_students_never_trigger_generation(env):
    store, m, cid = env
    c = publish(m, cid)                                         # xuất bản được dù chưa bài nào được sinh
    assert any(i.code == "lessons_not_generated" and i.level == "warning" for i in m.review(cid))
    w = CountingWriter()
    ln = LearnerService(store, LEARNER)
    e = ln.join(c.join_code, level="intermediate", days=14, minutes_per_day=60)
    ov = ln.overview(e.id)
    assert all(not l["generated"] for ch in ov["chapters"] for l in ch["lessons"])
    first = ov["chapters"][0]["lessons"][0]["id"]
    with pytest.raises(LessonNotGenerated):                     # bài chưa được mentor sinh: thông báo liên hệ mentor
        ln.start_lesson(e.id, first)
    assert w.calls == []

    gen = LessonGenerator(w)                                    # mentor sinh SAU khi đã xuất bản
    m.generate_lesson(cid, first, gen)
    assert len(w.calls) == 1 and w.calls[0][1] == "beginner"    # một lần gọi, theo trình độ của khóa
    r = ln.start_lesson(e.id, first)
    assert all("answer" not in q for q in r["lesson"]["quiz"])  # không lộ đáp án
    ln.start_lesson(e.id, first)
    assert len(w.calls) == 1                                    # học viên mở bao nhiêu lần cũng không gọi LLM
    assert [l["generated"] for l in ln.overview(e.id)["chapters"][0]["lessons"]].count(True) == 1
    with pytest.raises(CourseError):                            # sinh lại bài đã có cần xác nhận ghi đè
        m.generate_lesson(cid, first, gen)
    with pytest.raises(CourseLocked):                           # học viên đã mở bài: không sinh lại được nữa
        m.generate_lesson(cid, first, gen, overwrite=True)


def test_mentor_edit_is_snapshotted_and_validated(env):
    store, m, cid = env
    c = publish(m, cid)
    generate_all(store, m, cid)
    first = store.load_course(cid).outline.all_lessons()[0].id
    ln = LearnerService(store, LEARNER)
    e = ln.join(c.join_code)
    d = m.get_lesson(cid, first)["doc"]["content"]
    quiz = d["quiz"]
    with pytest.raises(CourseError):                            # đáp án phải nằm trong lựa chọn
        m.save_lesson(cid, first, {"quiz": [{"q": "x?", "answer": "Z", "options": ["A", "B"]}]})
    ln.start_lesson(e.id, first)                                # học viên chụp bản hiện tại
    with pytest.raises(CourseLocked):                           # đã có học viên học: bài bị khóa, chỉ tạo bản cập nhật
        m.save_lesson(cid, first, {"explanation": "Mentor đã sửa", "quiz": quiz})
    with pytest.raises(CourseLocked):
        m.generate_lesson(cid, first, LessonGenerator(CountingWriter()), overwrite=True)
    second = store.load_course(cid).outline.all_lessons()[1].id  # bài chưa ai mở: vẫn sửa được
    saved = m.save_lesson(cid, second, {"explanation": "Mentor đã sửa", "quiz": m.get_lesson(cid, second)["doc"]["content"]["quiz"]})
    assert saved["doc"]["edited_by_mentor"] and saved["doc"]["content"]["explanation"] == "Mentor đã sửa"
    with pytest.raises(CourseError):                            # không tự ghi đè bản mentor đã sửa
        m.generate_lesson(cid, second, LessonGenerator(CountingWriter()))


def test_lesson_zero_is_built_by_the_system(env):
    store, m, cid = env
    c = publish(m, cid)
    doc = store.load_course(cid).lesson_docs["L0"]
    assert doc.ready and "pip install pandas==2.2.2" in doc.content.explanation and doc.generation["source"] == "system"
    ln = LearnerService(store, LEARNER)
    e = ln.join(c.join_code)
    r = ln.start_lesson(e.id, "L0")                             # Bài 0 mở được ngay, không cần quiz, không khóa bài nào
    assert r["kind"] == "env" and r["lesson"]["quiz"] == []
    assert ln.overview(e.id)["lesson0"]["id"] == "L0"


def test_quiz_unlocks_next(env):
    store, m, cid = env
    c = publish(m, cid)
    generate_all(store, m, cid)
    ln = LearnerService(store, LEARNER)
    e = ln.join(c.join_code)
    order = [l.id for l in store.load_course(cid).outline.all_lessons()]
    ln.start_lesson(e.id, order[0])
    n = len(store.load_enrollment(e.id).lessons[order[0]].content.quiz)

    bad = ln.submit_quiz(e.id, order[0], {i: ["B", "B"] for i in range(n)})      # toàn sai => 1 sao
    assert not bad["passed"] and bad["avg_stars"] == 1 and bad["unlocked_lessons"] == []
    with pytest.raises(CourseError):
        ln.submit_quiz(e.id, order[0], {})                                          # thiếu câu
    ok = ln.submit_quiz(e.id, order[0], {i: ["A"] for i in range(n)})
    assert ok["passed"] and ok["avg_stars"] == 5 and ok["unlocked_lessons"] == [order[1]]


def test_writer_gets_this_courses_evidence(env):
    store, m, cid = env
    publish(m, cid)
    w = CountingWriter()
    m.generate_lesson(cid, store.load_course(cid).outline.all_lessons()[0].id, LessonGenerator(w))
    assert w.contexts_seen == store.load_course(cid).api_context and w.contexts_seen   # căn cứ lấy từ khóa, không từ writer


def test_second_try_gives_three_stars(env):
    store, m, cid = env
    c = publish(m, cid)
    generate_all(store, m, cid)
    ln = LearnerService(store, LEARNER)
    e = ln.join(c.join_code)
    lid = store.load_course(cid).outline.all_lessons()[0].id
    ln.start_lesson(e.id, lid)
    n = len(store.load_enrollment(e.id).lessons[lid].content.quiz)
    r = ln.submit_quiz(e.id, lid, {i: ["B", "A"] for i in range(n)})
    assert r["avg_stars"] == 3 and not r["passed"]          # 3 < 3,5


def test_project_flow_with_mentor_tests(env):
    store, m, cid = env
    c = publish(m, cid)
    generate_all(store, m, cid)
    ln = LearnerService(store, LEARNER)
    e = ln.join(c.join_code)
    with pytest.raises(CourseError):
        ln.project(e.id)                                    # khóa tới khi học xong
    for lid in [l.id for l in store.load_course(cid).outline.all_lessons()]:
        ln.start_lesson(e.id, lid)
        n = len(store.load_enrollment(e.id).lessons[lid].content.quiz)
        res = ln.submit_quiz(e.id, lid, {i: ["A"] for i in range(n)})
    assert res["project_unlocked"]

    view = ln.project(e.id)
    assert "reference_solution" not in str(view) and "print(1)" not in str(view)
    hidden = next(t for t in view["tests"] if t["id"] == "t2")
    assert "code" not in hidden                             # test ẩn không lộ code
    assert view["files"][0]["path"] == "diem.csv" and view["environment"]["packages"] == ["pandas==2.2.2"]

    sb = FakeSandbox({"t1"})
    r = ln.submit_project(e.id, "print(2)", sb, FeedbackMock())
    assert r["passed"] == 1 and r["total"] == 2 and r["score"] == pytest.approx(1 / 3, abs=0.01)
    assert sb.last_spec.tests and sb.last_spec.files and sb.last_spec.tests_id.startswith(cid)
    assert all(t["expected"] == "" for t in r["tests"] if t["id"] == "t2")    # test ẩn bị làm sạch
    assert r["status"] == "available"
    r = ln.submit_project(e.id, "print(3)", FakeSandbox({"t1", "t2"}), FeedbackMock())
    assert r["status"] == "completed"
    dash = m.dashboard(cid)
    assert dash["learners"][0]["project"] == "completed" and dash["learners"][0]["project_attempts"] == 2


def test_tests_validated_against_reference(env):
    _, m, cid = env
    issues = m.validate_tests_against_reference(cid, FakeSandbox({"t1"}))
    assert [i.ref for i in issues] == ["t2"]


def test_bad_test_case_rejected(env):
    _, m, cid = env
    with pytest.raises(CourseError):
        m.add_test_case(cid, TestCase("t9", "Lỗi cú pháp", code="def test_x(:\n"))
    with pytest.raises(CourseError):
        m.add_test_case(cid, TestCase("t1", "Trùng id", code="def test_x(submission):\n    pass\n"))


def test_join_is_idempotent_and_store_rejects_traversal(env):
    store, m, cid = env
    c = publish(m, cid)
    ln = LearnerService(store, LEARNER, LessonGenerator(CountingWriter()))
    assert ln.join(c.join_code).id == ln.join(c.join_code).id
    with pytest.raises(Exception):
        store.load_course("../../etc/passwd")


def test_enrichment_ignores_unknown_ids_and_extra_fields(env):
    store, m, cid = env
    m.generate_roadmap(cid, RoadmapGenerator(researcher=StubResearcher()))
    o = store.load_course(cid).outline
    n = apply_enrichment(o, {"chapters": [{"id": "C1", "title": "Nhập môn", "lessons": [
        {"id": "L1", "title": "Đọc dữ liệu", "objectives": ["Đọc CSV", ""]}, {"id": "L99", "title": "Bịa"}]}]})
    assert n == 1 and o.chapters[0].title == "Nhập môn" and o.find_lesson("L1")[2].objectives == ["Đọc CSV"]
    assert len(o.all_lessons()) == len(store.load_course(cid).outline.all_lessons())


def test_github_repo_parsing():
    assert github_repo("https://github.com/pandas-dev/pandas.git") == "pandas-dev/pandas"
    assert github_repo("ocornut/imgui") == "ocornut/imgui" and github_repo("https://evil.com/a/b") == ""


def test_project_uploads_and_file_submission(env):
    store, m, cid = env
    new = m.import_tests(cid, "tests.json", '{"tests": [{"id": "t9", "name": "io", "expected_output": "A 7.0\\n", "weight": 2}]}')
    assert new[0].kind == "io" and new[0].expected_stdout == "A 7.0\n"
    m.import_tests(cid, "test_extra.py", "def test_x(submission):\n    assert True\n")
    assert {t.id for t in store.load_course(cid).mini_project.test_cases} >= {"t1", "t2", "t9", "t_test_extra"}
    with pytest.raises(CourseError):                            # lỗi => không thay đổi gì
        m.import_tests(cid, "bad.json", '[{"id": "t1", "name": "x", "kind": "pytest", "code": "def nope(:"}]')
    with pytest.raises(CourseError):
        m.import_tests(cid, "tests.exe", "x")
    m.import_statement(cid, "de.md", "# Đề mới\nLàm đi")
    assert store.load_course(cid).mini_project.statement.startswith("# Đề mới")
    att = m.add_attachment(cid, "../de bai.pdf", b"%PDF-1.4 demo")
    assert att.name == "de_bai.pdf"
    with pytest.raises(CourseError):
        m.add_attachment(cid, "evil.exe", b"MZ")
    mp = store.load_course(cid).mini_project
    mp.title = "Đổi tên"
    m.set_mini_project(cid, mp)                                 # lưu đề không làm mất file đính kèm
    assert len(store.load_course(cid).mini_project.attachments) == 1
    d = m.duplicate(cid)
    assert m.attachment_file(d.id, att.id)[1].read_bytes() == b"%PDF-1.4 demo"

    c = publish(m, cid)
    generate_all(store, m, cid)
    ln = LearnerService(store, LEARNER)
    e = ln.join(c.join_code)
    for lid in [l.id for l in store.load_course(cid).outline.all_lessons()]:
        ln.start_lesson(e.id, lid)
        n = len(store.load_enrollment(e.id).lessons[lid].content.quiz)
        ln.submit_quiz(e.id, lid, {i: ["A"] for i in range(n)})
    assert ln.project(e.id)["attachments"][0]["name"] == "de_bai.pdf"
    assert "stored" not in str(ln.project(e.id)["attachments"])
    assert ln.attachment_file(e.id, att.id)[1].read_bytes() == b"%PDF-1.4 demo"
    with pytest.raises(CourseError):                            # khóa Python chỉ nhận .py
        ln.submit_project_file(e.id, "bai.cpp", "int main(){}", FakeSandbox({"t1"}), FeedbackMock())
    with pytest.raises(CourseError):
        ln.submit_project_file(e.id, "bai.py", "\x00\x01", FakeSandbox({"t1"}), FeedbackMock())
    r = ln.submit_project_file(e.id, "bai_cua_toi.py", "print(2)", FakeSandbox({"t1"}), FeedbackMock())
    assert r["passed"] == 1 and store.load_enrollment(e.id).project_attempts[-1].filename == "bai_cua_toi.py"
