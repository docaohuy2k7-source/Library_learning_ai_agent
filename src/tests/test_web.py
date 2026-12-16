"""Kiểm tra web demo: đăng nhập, phân quyền, luồng mentor -> học viên -> chấm, bằng máy chủ thật trên cổng ngẫu nhiên."""
import http.client
import json
import threading

import pytest

from learning_path.feedback import RunResult, TestResult
from study_agent.web import App, make_server, seed_demo


class StubSandbox:
    """Thay sandbox thật: đạt khi code có 'groupby'."""
    def run(self, code, spec, timeout_s=30):
        ok = "groupby" in code
        return RunResult("ok", 0, "", "", 5, "log1", [TestResult(t["id"], t["name"], ok, "A 7.0", "A 7.0" if ok else "1") for t in spec.tests])


class Client:
    def __init__(self, port):
        self.port, self.cookies = port, {}

    def call(self, method, path, body=None, raw=None, ctype="application/json"):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items())}
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        if data is not None:
            h["Content-Type"] = ctype
        c.request(method, path, data, h)
        r = c.getresponse()
        txt = r.read().decode()
        for sc in r.headers.get_all("Set-Cookie") or []:
            k, _, v = sc.split(";")[0].partition("=")
            self.cookies[k] = v
        try:
            return r.status, json.loads(txt)
        except ValueError:
            return r.status, txt

    def login(self, email, pw, role):
        return self.call("POST", "/api/login", {"email": email, "password": pw, "role": role})


@pytest.fixture()
def env(tmp_path):
    app = App(str(tmp_path), force_offline=True, sandbox_url="http://stub")
    app.sandbox = lambda: StubSandbox()
    app.async_env = False
    code = seed_demo(app)
    srv = make_server(app, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield app, srv.server_address[1], code
    srv.shutdown()


def test_login_rules(env):
    app, port, _ = env
    c = Client(port)
    assert c.login("mentor@liblearn.demo", "sai-mat-khau", "mentor")[0] == 401
    s, d = c.login("hocvien@liblearn.demo", "HocVien#2026", "mentor")
    assert s == 403 and "/student" in d["error"]
    assert c.login("mentor@liblearn.demo", "Mentor#2026", "")[0] == 400            # thiếu vai trò
    assert c.login("mentor@liblearn.demo", "Mentor#2026", "mentor")[0] == 200
    # mật khẩu không nằm dạng rõ trong file
    assert "Mentor#2026" not in (app.root / "users.json").read_text("utf-8")


def test_lockout_after_failures(env):
    _, port, _ = env
    c = Client(port)
    for _ in range(5):
        assert c.login("mentor@liblearn.demo", "x" * 8, "mentor")[0] == 401
    assert c.login("mentor@liblearn.demo", "Mentor#2026", "mentor")[0] == 429


def test_auth_and_roles(env):
    _, port, _ = env
    anon = Client(port)
    assert anon.call("GET", "/api/mentor/courses")[0] == 401
    assert anon.call("GET", "/api/learner/enrollments")[0] == 401
    st = Client(port)
    st.login("hocvien@liblearn.demo", "HocVien#2026", "learner")
    assert st.call("GET", "/api/learner/enrollments")[0] == 200
    assert st.call("GET", "/api/mentor/courses")[0] == 401                          # cookie mentor không có
    st.cookies["ll_mentor"] = st.cookies["ll_learner"]                             # giả mạo: dùng phiên học viên làm phiên mentor
    assert st.call("GET", "/api/mentor/courses")[0] == 403


def test_same_browser_both_roles(env):
    _, port, _ = env
    b = Client(port)                                                               # một trình duyệt, hai vai trò
    assert b.login("mentor@liblearn.demo", "Mentor#2026", "mentor")[0] == 200
    assert b.login("hocvien@liblearn.demo", "HocVien#2026", "learner")[0] == 200
    assert b.call("GET", "/api/mentor/courses")[0] == 200
    assert b.call("GET", "/api/learner/enrollments")[0] == 200
    assert b.call("GET", "/api/me?role=mentor")[1]["user"]["role"] == "mentor"
    b.call("POST", "/api/logout", {"role": "learner"})
    assert b.call("GET", "/api/learner/enrollments")[0] == 401
    assert b.call("GET", "/api/mentor/courses")[0] == 200


def test_input_hardening(env):
    _, port, _ = env
    c = Client(port)
    c.login("mentor@liblearn.demo", "Mentor#2026", "mentor")
    assert c.call("POST", "/api/mentor/courses", raw=b"title=x", ctype="application/x-www-form-urlencoded")[0] == 415   # CSRF qua form
    assert c.call("POST", "/api/mentor/courses", raw=b"{bad", ctype="application/json")[0] == 400
    assert c.call("GET", "/../../etc/passwd")[0] == 404
    assert c.call("GET", "/users.json")[0] == 404
    assert c.call("GET", "/api/mentor/courses/..%2f..%2fusers")[0] in (400, 404)


def test_other_mentor_cannot_touch_course(env):
    app, port, _ = env
    from course import Role
    app.users.add("m2@x.vn", "Mentor#2026", "Mentor 2", Role.MENTOR)
    a, b = Client(port), Client(port)
    a.login("mentor@liblearn.demo", "Mentor#2026", "mentor")
    b.login("m2@x.vn", "Mentor#2026", "mentor")
    cid = a.call("GET", "/api/mentor/courses")[1][0]["id"]
    assert b.call("GET", f"/api/mentor/courses/{cid}")[0] == 403
    assert b.call("GET", f"/api/mentor/courses/{cid}/submissions")[0] == 403


def test_full_flow(env):
    app, port, code = env
    m, l = Client(port), Client(port)
    m.login("mentor@liblearn.demo", "Mentor#2026", "mentor")
    l.login("hocvien@liblearn.demo", "HocVien#2026", "learner")
    assert l.call("POST", "/api/learner/join", {"code": "SAIMA1"})[0] == 400
    s, enr = l.call("POST", "/api/learner/join", {"code": code})
    assert s == 200
    eid, base = enr["id"], f"/api/learner/enrollments/{enr['id']}"
    ov = l.call("GET", base)[1]
    assert [x["status"] for x in ov["chapters"][0]["lessons"]] == ["available", "locked"]
    assert l.call("GET", base + "/project")[0] == 400                               # chưa học xong thì khóa
    assert l.call("POST", base + "/lessons/L2/start", {})[0] == 400                 # bài khóa

    for lid in ("L1", "L2"):
        les = l.call("POST", f"{base}/lessons/{lid}/start", {})[1]["lesson"]
        assert all("answer" not in q for q in les["quiz"])                          # không lộ đáp án
        key = json.loads(next((app.root / "enrollments").glob(f"{eid}.json")).read_text("utf-8"))["lessons"][lid]["content"]["quiz"]
        # kiểm tra từng câu: sai không lộ đáp án, sai + reveal thì lộ
        wrong = l.call("POST", f"{base}/lessons/{lid}/check", {"index": 0, "answer": "___"})[1]
        assert wrong == {"correct": False}
        assert l.call("POST", f"{base}/lessons/{lid}/check", {"index": 0, "answer": "___", "reveal": True})[1]["answer"] == key[0]["answer"]
        res = l.call("POST", f"{base}/lessons/{lid}/quiz", {"answers": {str(i): [q["answer"]] for i, q in enumerate(key)}})[1]
        assert res["passed"] and res["avg_stars"] == 5.0
    assert res["project_unlocked"]

    proj = l.call("GET", base + "/project")[1]
    assert "reference_solution" not in json.dumps(proj)                             # không lộ lời giải mẫu cho học viên
    bad = l.call("POST", base + "/submit", {"code": "print(1)"})[1]
    assert bad["passed"] == 0 and bad["status"] == "available"
    good = l.call("POST", base + "/submit", {"code": "df.groupby('lop')"})[1]
    assert good["status"] == "completed" and good["feedback"] is None               # offline: không có phản hồi AI giả

    cid = m.call("GET", "/api/mentor/courses")[1][0]["id"]
    subs = m.call("GET", f"/api/mentor/courses/{cid}/submissions")[1]
    assert len(subs) == 2 and all(s["review"] is None for s in subs)
    det = m.call("GET", f"/api/mentor/courses/{cid}/submissions/{eid}/2")[1]
    assert det["code"] == "df.groupby('lop')"
    rv = f"/api/mentor/courses/{cid}/submissions/{eid}/2"
    assert m.call("PUT", rv, {"score": 120, "comment": "", "status": "ok"})[0] == 400
    assert m.call("PUT", rv, {"score": 50, "comment": "ngắn", "status": "fix"})[0] == 400
    assert m.call("PUT", rv, {"score": 90, "comment": "Tốt lắm", "status": "ok"})[0] == 200
    seen = l.call("GET", base + "/project")[1]["attempts"]
    assert seen[1]["review"]["comment"] == "Tốt lắm" and seen[0]["review"] is None
    dash = m.call("GET", f"/api/mentor/courses/{cid}/dashboard")[1]
    assert dash["learners"][0]["name"] == "Học viên" and dash["learners"][0]["completed"] == 2


def test_mentor_authoring_and_publish_gate(env):
    _, port, _ = env
    m = Client(port)
    m.login("mentor@liblearn.demo", "Mentor#2026", "mentor")
    s, d = m.call("POST", "/api/mentor/courses", {"title": "Khóa mới", "library": "pandas", "version": "2.2.2", "language": "python"})
    assert s == 200
    cid = d["id"]
    assert m.call("POST", f"/api/mentor/courses/{cid}/publish", {})[0] == 409       # thiếu lộ trình/test: chặn xuất bản
    assert m.call("POST", f"/api/mentor/courses/{cid}/roadmap/blank", {})[0] == 200
    s, c = m.call("POST", f"/api/mentor/courses/{cid}/outline", {"ops": [{"op": "add_chapter", "title": "Chương 1"}]})
    assert s == 200 and c["outline"]["chapters"][0]["id"] == "C1"
    assert m.call("POST", f"/api/mentor/courses/{cid}/outline", {"ops": [{"op": "rename_lesson", "id": "L9", "title": "x"}]})[0] == 400
    assert m.call("POST", "/api/mentor/courses", {"title": "", "library": "x y", "version": "abc"})[0] == 400


# ---------------------------------------------------------------------------------------------
#  Bài kiểm tra (exam node) và bài thực hành chạy trên sandbox
# ---------------------------------------------------------------------------------------------

def _learn_all(l, app, base, eid):
    for lid in ("L1", "L2"):
        l.call("POST", f"{base}/lessons/{lid}/start", {})
        key = json.loads((app.root / "enrollments" / f"{eid}.json").read_text("utf-8"))["lessons"][lid]["content"]["quiz"]
        assert l.call("POST", f"{base}/lessons/{lid}/quiz", {"answers": {str(i): [q["answer"]] for i, q in enumerate(key)}})[1]["passed"]


def _join(env):
    app, port, code = env
    l = Client(port)
    l.login("hocvien@liblearn.demo", "HocVien#2026", "learner")
    eid = l.call("POST", "/api/learner/join", {"code": code})[1]["id"]
    return app, l, eid, f"/api/learner/enrollments/{eid}"


class SpyWriter:
    """Bọc writer: đếm mọi lần LLM bị gọi (học viên không được phép gây ra lần nào)."""
    def __init__(self, inner):
        self.inner, self.calls = inner, 0

    def __getattr__(self, k):
        return getattr(self.inner, k)

    def write(self, *a, **k):
        self.calls += 1
        return self.inner.write(*a, **k)

    def write_exam(self, *a, **k):
        self.calls += 1
        return []


def test_learner_actions_never_call_the_llm(env):
    app, l, eid, base = _join(env)
    spy = SpyWriter(app.lesson_writer)
    app.lesson_writer = spy
    _learn_all(l, app, base, eid)
    ex = l.call("GET", f"{base}/checkpoints/K1")[1]
    assert ex["source"] == "bank" and ex["questions"]
    assert l.call("POST", f"{base}/lessons/L1/regenerate", {})[0] == 404             # học viên không còn nút "soạn lại"
    assert spy.calls == 0


def test_exam_falls_back_to_lesson_quiz_without_ai(env):
    app, l, eid, base = _join(env)
    _learn_all(l, app, base, eid)
    ex = l.call("GET", f"{base}/checkpoints/K1")[1]
    assert ex["source"] == "bank" and ex["questions"] and all("answer" not in q for q in ex["questions"])
    sub = l.call("POST", f"{base}/checkpoints/K1/submit", {"answers": {q["ref"]: [] for q in ex["questions"]}})[1]
    assert not sub["passed"]
    assert l.call("GET", f"{base}/checkpoints/K1")[1]["source"] == "bank"


def test_exercise_run_on_sandbox(env):
    app, l, eid, base = _join(env)
    run = f"{base}/lessons/L1/exercises/0/run"
    assert l.call("POST", run, {"code": "x"})[0] == 400                            # chưa mở bài
    les = l.call("POST", f"{base}/lessons/L1/start", {})[1]
    assert les["exercises_done"] == [] and "solution" not in json.dumps(les["lesson"]["exercises"])
    path = app.root / "enrollments" / f"{eid}.json"
    d = json.loads(path.read_text("utf-8"))
    d["lessons"]["L1"]["content"]["exercises"][0].update(solution="print('A 7.0')", expected_output="A 7.0")
    path.write_text(json.dumps(d), "utf-8")
    assert l.call("POST", run, {"code": "   "})[0] == 400
    assert l.call("POST", f"{base}/lessons/L1/exercises/9/run", {"code": "x"})[0] == 400
    bad = l.call("POST", run, {"code": "print(1)"})[1]
    assert bad["judged"] and not bad["passed"] and bad["expected"] == "A 7.0" and bad["done"] == []
    good = l.call("POST", run, {"code": "df.groupby('lop')"})[1]
    assert good["passed"] and good["done"] == [0]
    assert "_expected" not in json.dumps(l.call("POST", f"{base}/lessons/L1/start", {})[1])        # không lộ cho người học
    assert l.call("POST", f"{base}/lessons/L1/start", {})[1]["exercises_done"] == [0]
    free = l.call("POST", f"{base}/lessons/L2/start", {})   # bài khóa
    assert free[0] == 400


def test_canon_output_ignores_memory_addresses():
    from course.service import canon_output
    a = "<pandas.core.groupby.generic.DataFrameGroupBy object at 0x740cdd83f7d0>\n"
    assert canon_output(a) == canon_output("<pandas.core.groupby.generic.DataFrameGroupBy object at 0x...>")
    assert canon_output("1  \n2\n") == canon_output("1\n2") and canon_output("1") != canon_output("2")


def test_mentor_flow_generate_edit_publish_and_notice(env):
    app, port, _ = env
    m, l = Client(port), Client(port)
    m.login("mentor@liblearn.demo", "Mentor#2026", "mentor")
    l.login("hocvien@liblearn.demo", "HocVien#2026", "learner")
    s, d = m.call("POST", "/api/mentor/courses", {"title": "Khóa B", "library": "pandas", "version": "2.2.2", "language": "python"})
    cid = d["id"]
    c = m.call("GET", f"/api/mentor/courses/{cid}")[1]
    assert c["env_status"]["state"] == "unavailable"                                   # stub sandbox không tự dựng được
    assert c["lesson_docs"]["L0"]["ready"] and c["lesson_docs"]["L0"]["source"] == "system"
    assert m.call("PUT", f"/api/mentor/courses/{cid}/env", {"runtime": "x"})[0] == 404       # không cấu hình tay được nữa
    base = f"/api/mentor/courses/{cid}"
    m.call("POST", base + "/roadmap/blank", {})
    m.call("POST", base + "/outline", {"ops": [{"op": "add_chapter", "title": "C"}, {"op": "add_lesson", "chapter": "C1", "title": "Bài A",
                                                   "api_names": ["DataFrame.groupby"], "objectives": ["Hiểu groupby"]}]})
    m.call("PUT", base + "/project", {"title": "P", "statement": "đề", "test_cases": [
        {"id": "t1", "name": "n", "kind": "io", "expected_stdout": "1", "weight": 1}], "reference_solution": "print(1)", "starter_code": "x"})
    s, pub = m.call("POST", base + "/publish", {})
    assert s == 200 and pub["join_code"]                                               # chưa sinh bài nào vẫn xuất bản được
    eid = l.call("POST", "/api/learner/join", {"code": pub["join_code"]})[1]["id"]
    s, d = l.call("POST", f"/api/learner/enrollments/{eid}/lessons/L1/start", {})
    assert s == 409 and d["code"] == "lesson_not_generated" and "liên hệ mentor" in d["error"]
    assert l.call("POST", base + "/lessons/L1/generate", {})[0] == 401                  # học viên không dùng được API của mentor
    s, g = m.call("POST", base + "/lessons/L1/generate", {})                            # mentor sinh sau khi đã xuất bản
    assert s == 200 and g["ready"] and g["doc"]["content"]["quiz"]
    assert m.call("POST", base + "/lessons/L1/generate", {})[0] == 400                 # cần overwrite
    q = g["doc"]["content"]["quiz"]
    s, g2 = m.call("PUT", base + "/lessons/L1", {"explanation": "Bài đã duyệt", "quiz": q})
    assert s == 200 and g2["doc"]["edited_by_mentor"]
    les = l.call("POST", f"/api/learner/enrollments/{eid}/lessons/L1/start", {})[1]["lesson"]
    assert les["explanation"] == "Bài đã duyệt"
    s, _ = m.call("POST", base + "/project/import-tests", {"filename": "t.json", "content": json.dumps([{"id": "t7", "name": "x", "expected_stdout": "2"}])})
    assert s in (400, 409)                                                              # khóa đã xuất bản: không sửa mini-project
    r0 = l.call("POST", f"/api/learner/enrollments/{eid}/lessons/L0/start", {})
    assert r0[0] == 200 and r0[1]["kind"] == "env"


def test_attachment_upload_and_download_permissions(env):
    app, port, _ = env
    m, l, anon = Client(port), Client(port), Client(port)
    m.login("mentor@liblearn.demo", "Mentor#2026", "mentor")
    l.login("hocvien@liblearn.demo", "HocVien#2026", "learner")
    cid = m.call("POST", "/api/mentor/courses", {"title": "K", "library": "pandas", "version": "2.2.2", "language": "python"})[1]["id"]
    import base64 as b64
    up = f"/api/mentor/courses/{cid}/project/attachments"
    assert m.call("POST", up, {"name": "de.pdf", "data": "%%%"})[0] == 400
    s, c = m.call("POST", up, {"name": "de.pdf", "data": b64.b64encode(b"%PDF-demo").decode()})
    assert s == 200
    aid = c["mini_project"]["attachments"][0]["id"]
    s, body = m.call("GET", up + f"/{aid}")
    assert s == 200 and body == "%PDF-demo"
    assert anon.call("GET", up + f"/{aid}")[0] == 401
    assert l.call("GET", up + f"/{aid}")[0] in (401, 403)
    assert m.call("DELETE", up + f"/{aid}")[1]["mini_project"]["attachments"] == []


def test_mentor_updates_published_course_and_learner_is_notified(env):
    app, port, _ = env
    m, l = Client(port), Client(port)
    m.login("mentor@liblearn.demo", "Mentor#2026", "mentor")
    l.login("hocvien@liblearn.demo", "HocVien#2026", "learner")
    s, c = m.call("POST", "/api/mentor/courses", {"title": "Upd", "library": "pandas", "language": "Python", "version": "2.2.2"})
    cid = c["id"]
    base = f"/api/mentor/courses/{cid}"
    m.call("POST", base + "/roadmap/blank", {})
    m.call("POST", base + "/outline", {"ops": [{"op": "add_chapter", "title": "C"}, {"op": "add_lesson", "chapter": "C1", "title": "Bài A",
                                                   "api_names": ["DataFrame.groupby"], "objectives": ["Hiểu groupby"]}]})
    m.call("PUT", base + "/project", {"title": "P", "statement": "đề", "test_cases": [
        {"id": "t1", "name": "n", "kind": "io", "expected_stdout": "1", "weight": 1}], "reference_solution": "print(1)", "starter_code": "x"})
    m.call("POST", base + "/lessons/L1/generate", {})
    s, pub = m.call("POST", base + "/publish", {})
    eid = l.call("POST", "/api/learner/join", {"code": pub["join_code"]})[1]["id"]
    l.call("POST", f"/api/learner/enrollments/{eid}/lessons/L1/start", {})
    s, err = m.call("PUT", base + "/lessons/L1", {"explanation": "x"})                    # bài đã có học viên học: khóa
    assert s == 400 and "bản cập nhật" in err["error"]
    assert m.call("POST", base + "/outline", {"ops": [{"op": "remove_lesson", "id": "L1"}]})[0] == 400
    s, r = m.call("POST", base + "/updates/revise/L1", {"tag": "Sửa lỗi"})
    assert s == 200 and r["pending_lessons"][0]["lesson"]["revision_of"] == "L1"
    rid = r["created"]
    s, r = m.call("POST", base + "/updates/release", {"message": "Đã sửa bài A"})
    assert s == 200 and r["released"]["lessons"][0]["id"] == rid and not r["pending_lessons"]
    rows = l.call("GET", "/api/learner/enrollments")[1]
    assert next(x for x in rows if x["id"] == eid)["unread"] == 1
    ov = l.call("GET", f"/api/learner/enrollments/{eid}")[1]
    assert ov["announcements"][0]["message"] == "Đã sửa bài A"
    les = [x for ch in ov["chapters"] for x in ch["lessons"]]
    assert [x["id"] for x in les] == ["L1", rid] and les[1]["tag"] == "Sửa lỗi" and les[0]["revised_by"] == [rid]
    assert l.call("POST", f"/api/learner/enrollments/{eid}/announcements/read", {})[0] == 200
    assert l.call("GET", f"/api/learner/enrollments/{eid}")[1]["unread"] == 0


def test_theme_is_saved_with_the_account(env):
    app, port, _ = env
    a = Client(port)
    a.login("hocvien@liblearn.demo", "HocVien#2026", "learner")
    assert a.call("PUT", "/api/me/prefs?role=learner", {"theme": "dark"})[0] == 200
    assert a.call("PUT", "/api/me/prefs?role=learner", {"theme": "neon"})[1]["prefs"]["theme"] == "dark"   # giá trị lạ bị bỏ qua
    assert Client(port).call("PUT", "/api/me/prefs?role=learner", {"theme": "dark"})[0] == 401
    b = Client(port)                                                                   # máy/phiên khác: vẫn nhận nền tối
    s, d = b.login("hocvien@liblearn.demo", "HocVien#2026", "learner")
    assert d["user"]["prefs"]["theme"] == "dark"
    assert b.call("GET", "/api/me?role=learner")[1]["user"]["prefs"]["theme"] == "dark"
    assert App(str(app.root), force_offline=True).users.prefs_of(app.users.check("hocvien@liblearn.demo", "HocVien#2026").id)["theme"] == "dark"
