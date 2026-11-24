"""CHẤM BÀI: kiểm tra kết quả chạy có đúng không.

Có 2 việc:
  check_example(...)    : kiểm tra code_example do planner sinh ra có chạy được không
  check_submission(...) : chấm code người học nộp khi làm bài tập
"""
from .runner import run_code, RunResult


def normalize(text: str) -> str:
    """Chuẩn hoá output trước khi so sánh, để không bị sai vì khoảng trắng thừa.

    - đổi xuống dòng kiểu Windows (\\r\\n) thành \\n
    - bỏ khoảng trắng ở cuối mỗi dòng
    - bỏ các dòng trống ở cuối
    """
    lines = text.replace("\r\n", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).rstrip("\n")


GOOD_STATUS = {"ok", "gui_opened"}          # các trạng thái coi là "chạy thành công"


def check_example(code: str, language: str, *, stdin: str = "",
                  expected_output: str | None = None, gui: bool = False,
                  build_flags: list[str] | None = None, python: str | None = None) -> dict:
    """Kiểm tra một code_example.

    Đạt khi: chạy thành công VÀ (nếu có expected_output) output khớp.
    """
    r: RunResult = run_code(code, language, stdin=stdin, gui=gui, build_flags=build_flags,
                            python=python)
    passed = r.status in GOOD_STATUS
    reason = r.status                                    # lý do mặc định = trạng thái chạy
    if passed and expected_output is not None and not gui:
        passed = normalize(r.stdout) == normalize(expected_output)
        reason = "ok" if passed else "wrong_output"      # chạy được nhưng in ra sai
    return {"passed": passed, "reason": reason, **r.to_dict()}


def check_submission(code: str, language: str, tests: list[dict],
                     build_flags: list[str] | None = None, stop_on_fail: bool = True,
                     python: str | None = None) -> dict:
    """Chấm bài người học với danh sách test.

    Mỗi test có dạng {"stdin": "...", "expected_output": "..."}.
    python: python của venv thư viện (lấy từ ensure_env(...)["python"]); None = SANDBOX_PYTHON.
    Kết quả "verdict":
      accepted | wrong_answer | compile_error | runtime_error | timeout | memory_limit | ...
    """
    results = []                                         # kết quả từng test
    verdict = "accepted"
    for i, test in enumerate(tests, start=1):
        r = run_code(code, language, stdin=test.get("stdin", ""), build_flags=build_flags,
                     python=python)
        expected = test.get("expected_output")
        if r.status != "ok":
            ok, why = False, r.status                    # không chạy được
        elif expected is not None and normalize(r.stdout) != normalize(expected):
            ok, why = False, "wrong_answer"              # chạy được nhưng sai đáp án
        else:
            ok, why = True, "ok"
        results.append({
            "test": i, "passed": ok, "reason": why,
            "stdout": r.stdout, "stderr": r.stderr, "time": round(r.time, 3),
            # chỉ hiện đáp án đúng nếu test không bị đánh dấu ẩn
            "expected_output": None if test.get("hidden") else expected,
        })
        if not ok:
            verdict = why
            if why == "compile_error" or stop_on_fail:   # lỗi biên dịch thì các test sau cũng lỗi
                break
    return {
        "verdict": verdict,
        "passed_tests": sum(t["passed"] for t in results),
        "total_tests": len(tests),
        "tests": results,
    }
