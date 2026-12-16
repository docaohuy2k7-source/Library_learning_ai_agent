"""Kiểm thử sandbox. Chạy:  cd src/lib-sandbox && python -m pytest tests -q

Phần "hợp đồng" dùng đúng HttpSandbox + classify của app (src/learning_path/feedback.py) để chắc rằng
máy chủ /run nói đúng "ngôn ngữ" mà app mong đợi.
"""
import importlib.metadata as md
import json
import os
import shutil
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))                 # import sandbox
sys.path.insert(0, str(HERE.parent.parent))          # import learning_path của app

from sandbox import config, run_code                  # noqa: E402
from sandbox.runner import isolation_status          # noqa: E402
from sandbox.server import make_server                # noqa: E402
from learning_path.feedback import HttpSandbox, ProjectSpec, classify, find_line  # noqa: E402

FULL = isolation_status()["level"] == "full"
needs_full = pytest.mark.skipif(not FULL, reason="máy không cho mount/pid namespace")


def _ver(name):
    try:
        return md.version(name)
    except md.PackageNotFoundError:
        return None


PANDAS, PYTEST = _ver("pandas"), md.version("pytest")      # thư viện thật đang cài, dùng làm "library" của bài


# ------------------------------------------------------------------ run_code
def test_basic_python_and_clean_env(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "secret123")
    r = run_code("import os; print(os.environ.get('GITHUB_TOKEN')); print(sorted(os.environ)[:1])", "python")
    assert r.status == "ok" and r.stdout.startswith("None")


def test_timeout_and_memory_and_syntax():
    assert run_code("while True: pass", "python", time_limit=1).status == "timeout"
    if os.name == "posix":                              # Windows không giới hạn được RAM
        assert run_code("x=[0]*10**9", "python").status == "memory_limit"
    r = run_code("print(", "python")
    assert r.status == "runtime_error" and "SyntaxError" in r.stderr
    assert 'File "main.py"' in r.stderr and "sandbox-runs" not in r.stderr     # không lộ đường dẫn máy chủ


def test_compiled_languages():
    assert run_code('#include <iostream>\nint main(){std::cout<<"hi";}', "c++").stdout == "hi"
    assert run_code("int main(){ return 1 }", "cpp").status == "compile_error"
    if shutil.which("javac"):
        assert run_code('public class A{public static void main(String[] a){System.out.print("j");}}', "java").stdout == "j"


@pytest.mark.skipif(not shutil.which("node"), reason="không có node")
def test_javascript():
    r = run_code("console.log(1+2)", "javascript")
    assert (r.status, r.stdout.strip()) == ("ok", "3")


def test_extra_files_and_local_import():
    r = run_code("import helper\nprint(open('d.txt').read().strip(), helper.X)", "python",
                 files={"d.txt": "data\n", "helper.py": "X = 42"})
    assert (r.status, r.stdout.strip()) == ("ok", "data 42")


def test_relative_sandbox_python_is_resolved_from_project_root(monkeypatch):
    import importlib
    monkeypatch.setenv("SANDBOX_PYTHON", "envs/foo/bin/python")
    cfg = importlib.reload(config)
    try:
        assert Path(cfg.PYTHON) == cfg.PROJECT_ROOT / "envs/foo/bin/python"
    finally:
        monkeypatch.undo()
        importlib.reload(config)


def test_missing_python_is_a_clear_internal_error(monkeypatch):
    r = run_code("print(1)", "python", python="/nonexistent/python")
    assert r.status == "internal_error" and "SANDBOX_PYTHON" in r.stderr


@needs_full
def test_isolation_hides_secrets_processes_and_tmp():
    env_file = config.PROJECT_ROOT / ".env"
    existed = env_file.exists()
    if not existed:
        env_file.write_text("GITHUB_TOKEN=supersecret\n")
    try:
        r = run_code(f"print(repr(open({str(env_file)!r}).read()))", "python")
        assert "supersecret" not in r.stdout
    finally:
        if not existed:
            env_file.unlink()
    assert run_code("import os;print([p for p in os.listdir('/proc') if p.isdigit()])", "python").stdout.strip() == "['1']"
    assert run_code("print(1)", "python").status == "ok"
    run_code("open('/var/tmp/leak','w').write('x')", "python")
    assert not Path("/var/tmp/leak").exists()
    assert run_code("import socket;socket.create_connection(('1.1.1.1',80),2)", "python").status == "runtime_error"


# ------------------------------------------------------------------ máy chủ /run qua HttpSandbox của app
@pytest.fixture(scope="module")
def server(tmp_path_factory):
    config.LOG_DIR = tmp_path_factory.mktemp("logs")
    srv = make_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def spec(tests, files=(), lib="pytest", ver=PYTEST, tid="c1-abc"):
    return ProjectSpec(title="t", statement="s", tests_id=tid, library=lib, version=ver, allowed_apis=[],
                       tests=tests, files=list(files), environment={"runtime": "Python 3.12", "packages": []})


def run(server, code, tests, **kw):
    return HttpSandbox(server).run(code, spec(tests, **kw))


IO = {"id": "t1", "name": "cộng", "kind": "io", "stdin": "1 2\n", "expected_stdout": "3"}


def test_io_pass_and_fail(server):
    ok = run(server, "a,b=map(int,input().split());print(a+b)", [IO])
    assert ok.status == "ok" and ok.tests[0].passed and ok.log_id
    bad = run(server, "a,b=map(int,input().split());print(a*b+5)", [IO])
    assert bad.status == "ok" and not bad.tests[0].passed and bad.tests[0].actual.strip() == "7"
    assert classify(bad, bad.tests[0]) == "wrong_value"


def test_io_runtime_error_syntax_and_timeout(server):
    r = run(server, "print(1/0)", [IO])
    assert r.status == "error" and classify(r, r.tests[0]) == "runtime_exception" and find_line(r, r.tests[0]) == 1
    r = run(server, "print(", [IO])
    assert r.status == "error" and classify(r, r.tests[0]) == "syntax"
    r = run(server, "while True: pass", [IO], tid="slow")
    assert r.status == "timeout" and classify(r, r.tests[0]) == "timeout"


PYTEST_OK = {"id": "p1", "name": "đọc csv", "kind": "pytest",
             "code": "def test_x(submission):\n    assert submission.total() == 3\n"}


def test_pytest_pass_fail_and_files(server):
    files = [{"path": "d.csv", "content": "a\n1\n2\n"}]
    good = "def total():\n    return sum(int(x) for x in open('d.csv').read().split()[1:])\n"
    r = run(server, good, [PYTEST_OK], files=files)
    assert r.status == "ok" and r.tests[0].passed and r.log_id
    r = run(server, good.replace("sum(", "1+sum("), [PYTEST_OK], files=files)
    assert r.status == "ok" and not r.tests[0].passed
    # assertion trượt KHÔNG được bị coi là "không có output" (actual phải khác rỗng)
    assert classify(r, r.tests[0]) == "wrong_value" and "AssertionError" in r.tests[0].message
    assert find_line(r, r.tests[0]) is None            # assert nằm trong code test của mentor: không có dòng nào của người học để chỉ
    r = run(server, "def total():\n    return int('x')\n", [PYTEST_OK], files=files)
    assert classify(r, r.tests[0]) == "runtime_exception" and find_line(r, r.tests[0]) == 2   # lỗi trong code người học: chỉ đúng dòng


def test_pytest_learner_import_error_and_mixed_tests(server):
    r = run(server, "def total(:\n", [PYTEST_OK])
    assert r.status == "error" and not r.tests[0].passed and classify(r, r.tests[0]) == "syntax"
    r = run(server, "def total():\n    return 3\n", [PYTEST_OK, {**IO, "stdin": "", "expected_stdout": ""}])
    assert [t.id for t in r.tests] == ["p1", "t1"] and r.tests[0].passed


def test_pytest_timeout_keeps_finished_tests(server, monkeypatch):
    slow = {"id": "p2", "name": "chậm", "kind": "pytest", "code": "def test_s(submission):\n    submission.hang()\n"}
    config.PYTEST_TIME_LIMIT = 3
    code = "def total():\n    return 3\ndef hang():\n    while True: pass\n"
    r = run(server, code, [PYTEST_OK, slow], tid="pt")
    assert r.status == "timeout"
    assert r.tests[0].passed and not r.tests[1].passed


def test_version_mismatch_is_refused_without_log_id(server):
    r = run(server, "print(1)", [IO], lib="pandas", ver="0.0.1", tid="v")
    assert r.status == "error" and r.log_id == "" and not r.tests
    assert "0.0.1" in r.stderr and classify(r, None) == "environment"


@pytest.mark.skipif(PANDAS is None, reason="chưa cài pandas")
def test_real_library_version_ok(server):
    t = {"id": "p1", "name": "pandas", "kind": "pytest",
         "code": "def test_df(submission):\n    assert submission.df().a.sum() == 3\n"}
    code = "import pandas as pd\ndef df():\n    return pd.DataFrame({'a':[1,2]})\n"
    r = run(server, code, [t], lib="pandas", ver=PANDAS, tid="pd")
    assert r.status == "ok" and r.tests[0].passed, r


def test_log_evidence_and_health(server):
    r = run(server, "print(1)", [{**IO, "expected_stdout": "1", "stdin": ""}], tid="logme")
    entry = json.load(urllib.request.urlopen(f"{server}/logs/{r.log_id}"))
    assert entry["tests_id"] == "logme" and entry["tests"] == [{"id": "t1", "passed": True}]
    assert "code" not in entry and entry["code_sha256"]
    assert json.load(urllib.request.urlopen(f"{server}/health"))["status"] == "ok"
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(f"{server}/logs/../../etc/passwd")
    assert e.value.code == 404


@pytest.mark.parametrize("body,code", [
    (b"not json", 400),
    (json.dumps({"code": ""}).encode(), 400),
    (json.dumps({"code": "x", "files": [{"path": "../evil", "content": ""}]}).encode(), 400),
    (json.dumps({"code": "x", "files": [{"path": "/etc/x", "content": ""}]}).encode(), 400),
    (json.dumps({"code": "x", "files": [{"path": "submission.py", "content": ""}]}).encode(), 400),
    (json.dumps({"code": "x", "tests": [{"id": "a"}, {"id": "a"}]}).encode(), 400),
    (b"x" * (config.MAX_BODY_BYTES + 1), 413),
])
def test_bad_requests(server, body, code):
    req = urllib.request.Request(server + "/run", data=body, headers={"Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == code
