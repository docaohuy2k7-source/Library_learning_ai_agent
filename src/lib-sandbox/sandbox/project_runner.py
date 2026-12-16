"""CHẤM MINI-PROJECT: phần xử lý đằng sau POST /run (hợp đồng với learning_path/feedback.py: HttpSandbox).

Nhận (JSON):
  code, tests_id, library, version, timeout_s,
  tests       : [{id, name, kind, code, stdin, expected_stdout, weight}]   kind = "pytest" | "io"
  files       : [{path, content}]      dữ liệu mẫu đặt cạnh bài làm
  environment : {runtime, packages}    (tuỳ chọn thêm "language")
Trả về (đúng các trường RunResult của app):
  {status: ok|error|timeout, exit_code, stdout, stderr, duration_ms, log_id,
   tests: [{id, name, passed, expected, actual, message, traceback}], warnings: [...]}

Quy ước trạng thái:
  ok      = chương trình của người học chạy xong (test có thể đạt hoặc trượt)
  error   = chương trình không chạy được / bị lỗi (cú pháp, import, exception, biên dịch...) hoặc sandbox lỗi
  timeout = có phần chạy quá thời gian
`log_id` chỉ có khi code người học THỰC SỰ đã được chạy (app dùng nó làm bằng chứng "đã chạy thật").

Test kind="pytest": `code` là hàm test_*, nhận fixture `submission` (module của người học).
Test kind="io"    : chạy chương trình với `stdin`, so `stdout` với `expected_stdout`.
Giới hạn đã biết: với kind="pytest", code người học và pytest chạy CHUNG một tiến trình (cần cho fixture
`submission`), nên người cố tình phá có thể giả kết quả đạt. Test ẩn/cổng điểm quan trọng nên dùng kind="io".
"""
import json
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import config, envs
from .checker import normalize
from .languages import get_language, language_from_runtime
from .runner import RunResult, run_code, run_command, sandbox_dir, safe_relpath, scrub_paths

MAX_TESTS, MAX_FILES, MAX_FILES_BYTES = 200, 50, 5 * 1024 * 1024
MAX_FIELD = 4000                       # mỗi trường actual/traceback giữ tối đa chừng này ký tự
MAX_STREAM = 20000
RESERVED = ("submission.py", "_sbx_tests")
_ID_OK = re.compile(r"^[0-9a-f]{32}$")


class BadRequest(ValueError):
    """Request sai định dạng => HTTP 400."""


# ----------------------------------------------------------------- plugin pytest (chạy trong sandbox)
CONFTEST = r'''
import importlib, json, os, sys, traceback
import pytest

_HIDE = ("_pytest", "pluggy", "_sbx_tests", "<frozen")     # frame của pytest / của chính sandbox: không hiện cho người học


def _clean_traceback(excinfo):
    """Traceback kiểu Python thường nhưng chỉ giữ frame của người học và thư viện (bỏ pytest, bỏ code test)."""
    frames = [f for f in traceback.extract_tb(excinfo.tb) if not any(h in f.filename for h in _HIDE)]
    head = "Traceback (most recent call last):\n" if frames else ""
    return head + "".join(traceback.format_list(frames)) + "".join(
        traceback.format_exception_only(excinfo.type, excinfo.value))

REPORT = os.environ.get("SBX_REPORT")


def _emit(d):
    if REPORT:                                  # mở/đóng mỗi lần: chương trình chết giữa chừng vẫn còn kết quả đã ghi
        with open(REPORT, "a", encoding="utf-8") as f:
            f.write(json.dumps(d, ensure_ascii=False) + "\n")


@pytest.fixture(scope="session")
def submission():
    """Module của người học (submission.py cạnh thư mục test). Lỗi import => mọi test báo lỗi đó."""
    root = os.getcwd()
    if root not in sys.path:
        sys.path.insert(0, root)
    return importlib.import_module("submission")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    if rep.when == "call" or (rep.when in ("setup", "teardown") and not rep.passed):
        msg, tb = "", ""
        if call.excinfo is not None:
            msg = "%s: %s" % (call.excinfo.typename, str(call.excinfo.value))
            try:                                  # traceback kiểu Python thường: File "submission.py", line N, in f
                tb = _clean_traceback(call.excinfo)
            except Exception:
                tb = msg
        elif rep.skipped:
            msg = "Test bị bỏ qua (skip)"
        _emit({"file": item.path.name, "name": item.name, "when": rep.when, "outcome": rep.outcome,
               "assertion": bool(call.excinfo is not None and call.excinfo.errisinstance(AssertionError)),
               "message": msg, "traceback": tb})


def pytest_collectreport(report):
    if report.failed:
        _emit({"file": os.path.basename(str(report.nodeid).split("::")[0]), "name": "(collect)", "when": "collect",
               "outcome": "failed", "assertion": False, "message": "Lỗi khi nạp file test",
               "traceback": str(report.longrepr)})
'''


# ----------------------------------------------------------------- kiểm tra request
def _text(v, name, limit) -> str:
    if v is None:
        return ""
    if not isinstance(v, str):
        raise BadRequest(f"`{name}` phải là chuỗi.")
    if len(v) > limit:
        raise BadRequest(f"`{name}` dài quá {limit} ký tự.")
    return v


def validate(req) -> dict:
    """Kiểm tra và chuẩn hoá request; sai thì ném BadRequest (kèm lý do cụ thể)."""
    if not isinstance(req, dict):
        raise BadRequest("Body phải là một JSON object.")
    code = _text(req.get("code"), "code", config.MAX_CODE_CHARS)
    if not code.strip():
        raise BadRequest("`code` rỗng.")
    tests = req.get("tests") or []
    if not isinstance(tests, list) or len(tests) > MAX_TESTS:
        raise BadRequest(f"`tests` phải là danh sách tối đa {MAX_TESTS} phần tử.")
    clean_tests, seen = [], set()
    for i, t in enumerate(tests):
        if not isinstance(t, dict):
            raise BadRequest(f"tests[{i}] phải là object.")
        tid = str(t.get("id") or f"t{i + 1}")
        if tid in seen:
            raise BadRequest(f"Trùng id test: {tid!r}.")
        seen.add(tid)
        kind = str(t.get("kind") or "io")
        clean_tests.append({"id": tid, "name": str(t.get("name") or tid), "kind": kind,
                            "code": _text(t.get("code"), f"tests[{i}].code", 100_000),
                            "stdin": _text(t.get("stdin"), f"tests[{i}].stdin", 1_000_000),
                            "expected_stdout": _text(t.get("expected_stdout"), f"tests[{i}].expected_stdout", 1_000_000)})
    files = req.get("files") or []
    if not isinstance(files, list) or len(files) > MAX_FILES:
        raise BadRequest(f"`files` phải là danh sách tối đa {MAX_FILES} file.")
    clean_files, total = {}, 0
    for i, f in enumerate(files):
        if not isinstance(f, dict):
            raise BadRequest(f"files[{i}] phải là object.")
        try:
            path = str(safe_relpath(f.get("path", "")))
        except ValueError as e:
            raise BadRequest(str(e)) from None
        if path.split("/")[0] in RESERVED:
            raise BadRequest(f"Tên file {path!r} trùng tên dành riêng của sandbox.")
        content = _text(f.get("content"), f"files[{i}].content", MAX_FILES_BYTES)
        total += len(content.encode())
        if total > MAX_FILES_BYTES:
            raise BadRequest("Tổng dung lượng `files` quá lớn.")
        clean_files[path] = content
    env = req.get("environment") or {}
    if not isinstance(env, dict):
        raise BadRequest("`environment` phải là object.")
    packages = env.get("packages") or []
    if not isinstance(packages, list):
        raise BadRequest("`environment.packages` phải là danh sách.")
    try:
        timeout_s = float(req.get("timeout_s") or 30)
    except (TypeError, ValueError):
        raise BadRequest("`timeout_s` phải là số.") from None
    language = env.get("language") or req.get("language") or language_from_runtime(env.get("runtime")) or "python"
    try:
        language = get_language(str(language)).name
    except ValueError as e:
        raise BadRequest(str(e)) from None
    return {"code": code, "tests": clean_tests, "files": clean_files, "tests_id": str(req.get("tests_id") or ""),
            "library": str(req.get("library") or ""), "version": str(req.get("version") or ""),
            "packages": [str(p) for p in packages], "runtime": str(env.get("runtime") or ""),
            "timeout_s": max(1.0, min(timeout_s, config.MAX_TOTAL_SECONDS)), "language": language}


# ----------------------------------------------------------------- kết quả từng test
def _cut(s: str, n: int = MAX_FIELD) -> str:
    return s if len(s) <= n else s[:n] + "\n...[bị cắt bớt]"


def _res(t: dict, passed: bool, *, expected="", actual="", message="", traceback="") -> dict:
    return {"id": t["id"], "name": t["name"], "passed": passed, "expected": _cut(expected),
            "actual": _cut(actual), "message": _cut(message), "traceback": _cut(traceback)}


def _not_run(t: dict, why: str) -> dict:
    return _res(t, False, message=why)


# ----------------------------------------------------------------- test kind="pytest"
def _run_pytest(cases: list[dict], req: dict, python: str, budget: float) -> tuple[list[dict], RunResult, bool]:
    """Chạy toàn bộ test pytest trong 1 phiên. Trả về (kết quả từng test, RunResult, đã_chạy_code_người_học)."""
    files = {**req["files"], "submission.py": req["code"], "_sbx_tests/conftest.py": CONFTEST}
    names = {}
    for i, t in enumerate(cases):
        fname = f"test_case{i:03d}.py"
        names[fname] = t
        files[f"_sbx_tests/{fname}"] = t["code"]
    with sandbox_dir(files) as (base, workdir):
        report = base / "report.jsonl"
        report.write_text("")
        cmd = [python, "-E", "-s", "-m", "pytest", "-p", "no:cacheprovider", "-p", "no:terminal", "-s", "-W", "ignore", "--rootdir", ".", "_sbx_tests"]
        limit = max(1.0, min(budget, config.PYTEST_TIME_LIMIT))
        run = run_command(cmd, base, workdir, time_limit=limit, memory_mb=config.MEMORY_MB,
                          extra_env={"SBX_REPORT": str(report)})
        entries = []
        for line in report.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                entries.append(json.loads(line))
            except ValueError:
                pass                                  # dòng ghi dở khi bị giết giữa chừng
        entries = [e | {"traceback": scrub_paths(e.get("traceback", ""), base, workdir)} for e in entries]

    if run.status == "internal_error":
        return [_not_run(t, "Sandbox không chạy được test: " + run.stderr) for t in cases], run, False
    if "No module named pytest" in run.stderr:
        run = RunResult("internal_error", stderr="Môi trường Python của sandbox chưa cài pytest "
                                                 f"({python}). Chạy: {python} -m pip install pytest",
                        time=run.time)
        return [_not_run(t, run.stderr) for t in cases], run, False

    results = []
    for fname, t in names.items():
        mine = [e for e in entries if e["file"] == fname]
        bad = [e for e in mine if e["outcome"] != "passed"]
        if bad:
            e = bad[0]
            results.append(_res(t, False, message=e["message"], traceback=e["traceback"],
                                actual=e["message"] if e["assertion"] else ""))
        elif mine:
            results.append(_res(t, True))
        elif run.status == "timeout":
            results.append(_not_run(t, "Không chạy xong vì quá thời gian."))
        else:
            results.append(_not_run(t, "Không có hàm test_* nào được chạy (kiểm tra code của test)."
                                    if run.status == "ok" else "Test không chạy được (chương trình bị dừng đột ngột)."))
    if run.status == "runtime_error" and run.exit_code == 1:
        run.status, run.exit_code = "ok", 0           # pytest thoát mã 1 = chạy xong nhưng có test trượt: không phải lỗi
    setup_failed = any(e["when"] in ("setup", "collect") for e in entries)
    if run.status == "ok" and (setup_failed or run.exit_code not in (0, 1)):
        run.status = "error"                          # vd import submission lỗi, hoặc pytest không chạy bình thường
    elif run.status == "runtime_error":
        run.status = "error"
    if run.status == "error" and not run.stderr.strip():
        first = next((r for r in results if r["traceback"]), None)
        run.stderr = first["traceback"] if first else run.stderr
    return results, run, True


# ----------------------------------------------------------------- test kind="io"
def _run_io(cases: list[dict], req: dict, python: str, deadline: float) -> tuple[list[dict], RunResult | None, bool]:
    results, worst, ran = [], None, False
    submission = "submission.py" if req["language"] == "python" else None
    for idx, t in enumerate(cases):
        remaining = deadline - time.monotonic()
        if remaining < 0.5:
            results += [_not_run(x, "Hết thời gian tổng của lần chấm.") for x in cases[idx:]]
            if worst is None or worst.status == "ok":
                worst = RunResult("timeout", stderr="Hết thời gian tổng của lần chấm.")
            break
        r = run_code(req["code"], req["language"], stdin=t["stdin"], files=req["files"], python=python,
                     src_name=submission, time_limit=min(config.TIME_LIMIT, remaining))
        if r.status == "internal_error":
            results += [_not_run(x, "Sandbox không chạy được: " + r.stderr) for x in cases[idx:]]
            return results, r, ran
        ran = True
        expected = t["expected_stdout"]
        if r.status == "ok" and normalize(r.stdout) == normalize(expected):
            results.append(_res(t, True, expected=expected, actual=r.stdout))
        else:
            msg = {"ok": "Kết quả in ra khác kỳ vọng", "timeout": "Chạy quá thời gian cho phép",
                   "compile_error": "Lỗi biên dịch", "memory_limit": "Vượt giới hạn bộ nhớ",
                   "output_limit": "In ra quá nhiều dữ liệu"}.get(r.status, "Chương trình bị lỗi khi chạy")
            results.append(_res(t, False, expected=expected, actual=r.stdout, message=msg, traceback=r.stderr))
        if worst is None or (r.status != "ok" and worst.status == "ok"):
            worst = r                                 # giữ lại lần chạy "xấu nhất" đầu tiên để báo trạng thái chung
        if r.status == "compile_error":               # lỗi biên dịch: các test sau chắc chắn cũng lỗi y hệt
            results += [_res(x, False, message="Lỗi biên dịch", traceback=r.stderr, expected=x["expected_stdout"])
                        for x in cases[idx + 1:]]
            break
    return results, worst, ran


# ----------------------------------------------------------------- hàm chính
def run_project(raw_request: dict) -> dict:
    """Chấm 1 bài nộp. Ném BadRequest nếu request sai; mọi lỗi khác (của code người học) nằm trong kết quả."""
    req = validate(raw_request)
    start = time.monotonic()
    deadline = start + req["timeout_s"]
    out = {"status": "ok", "exit_code": 0, "stdout": "", "stderr": "", "duration_ms": 0, "log_id": "",
           "tests": [], "warnings": []}

    def finish(status, ran, **kw):
        out.update(kw)
        out["status"] = status
        out["duration_ms"] = int((time.monotonic() - start) * 1000)
        out["stdout"], out["stderr"] = _cut(out["stdout"], MAX_STREAM), _cut(out["stderr"], MAX_STREAM)
        if ran:
            out["log_id"] = uuid.uuid4().hex
        _write_log(out, req)
        return out

    # ---- môi trường thư viện đúng phiên bản ----
    python = config.PYTHON
    if req["language"] == "python":
        env = envs.python_for(req["library"], req["version"], req["packages"])
        out["warnings"] += env["warnings"]
        if env["error"]:
            return finish("error", False, stderr="Lỗi môi trường (chưa chạy code của người học): " + env["error"])
        python = env["python"]

    pytest_cases = [t for t in req["tests"] if t["kind"] == "pytest"]
    io_cases = [t for t in req["tests"] if t["kind"] == "io"]
    other = [t for t in req["tests"] if t["kind"] not in ("pytest", "io")]
    results: dict[str, dict] = {}
    statuses, stdout, stderr, ran, exit_code = [], "", "", False, 0

    if pytest_cases:
        if req["language"] != "python":
            for t in pytest_cases:
                results[t["id"]] = _not_run(t, "Test kind=pytest chỉ chạy được với Python.")
            statuses.append("error")
        else:
            res, run, executed = _run_pytest(pytest_cases, req, python, deadline - time.monotonic())
            results.update({r["id"]: r for r in res})
            statuses.append(run.status if run.status != "internal_error" else "error")
            stdout, stderr, ran, exit_code = stdout + run.stdout, stderr + run.stderr, ran or executed, run.exit_code or 0
    if io_cases:
        res, worst, executed = _run_io(io_cases, req, python, deadline)
        results.update({r["id"]: r for r in res})
        ran = ran or executed
        if worst is not None:
            statuses.append({"ok": "ok", "timeout": "timeout", "memory_limit": "error",
                             "output_limit": "error"}.get(worst.status, "error"))
            if worst.status != "ok":
                stdout, stderr, exit_code = stdout + worst.stdout, stderr + worst.stderr, worst.exit_code or 0
    for t in other:
        results[t["id"]] = _not_run(t, f"kind {t['kind']!r} không được hỗ trợ (chỉ pytest | io).")
        statuses.append("error")
    if not req["tests"]:                              # không có test nào: chỉ chạy thử chương trình
        r = run_code(req["code"], req["language"], files=req["files"], python=python,
                     src_name="submission.py" if req["language"] == "python" else None,
                     time_limit=min(config.TIME_LIMIT, req["timeout_s"]))
        statuses.append({"ok": "ok", "timeout": "timeout"}.get(r.status, "error"))
        stdout, stderr, exit_code, ran = r.stdout, r.stderr, r.exit_code or 0, r.status != "internal_error"

    status = "timeout" if "timeout" in statuses else "error" if "error" in statuses else "ok"
    return finish(status, ran, exit_code=exit_code, stdout=stdout, stderr=stderr,
                  tests=[results[t["id"]] for t in req["tests"]])


# ----------------------------------------------------------------- nhật ký (bằng chứng "đã chạy thật")
def _write_log(out: dict, req: dict) -> None:
    """Ghi lại mỗi lần chấm. Không lưu code người học, chỉ lưu mã băm để đối chiếu."""
    import hashlib
    if not out["log_id"]:
        return
    entry = {"log_id": out["log_id"], "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "tests_id": req["tests_id"], "library": req["library"], "version": req["version"],
             "language": req["language"], "code_sha256": hashlib.sha256(req["code"].encode()).hexdigest(),
             "status": out["status"], "duration_ms": out["duration_ms"],
             "tests": [{"id": t["id"], "passed": t["passed"]} for t in out["tests"]], "warnings": out["warnings"]}
    try:
        config.LOG_DIR.mkdir(parents=True, exist_ok=True)
        (config.LOG_DIR / f"{out['log_id']}.json").write_text(json.dumps(entry, ensure_ascii=False, indent=2),
                                                              encoding="utf-8")
    except OSError:
        pass                                          # không ghi được log thì vẫn trả kết quả chấm


def read_log(log_id: str) -> dict | None:
    if not _ID_OK.match(log_id or ""):
        return None
    path = Path(config.LOG_DIR) / f"{log_id}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
