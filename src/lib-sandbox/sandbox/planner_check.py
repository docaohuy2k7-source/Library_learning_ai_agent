"""Kiểm tra file JSON của planner (dạng: library, version, chapters[].lessons[]).

Với mỗi lesson có "code_example":
  1. Chạy code_example trong sandbox, chạy được thì đặt "verified": true, lỗi thì false.
  2. (tuỳ chọn) Với câu quiz loại "code_output" có code trong ```...```:
     chạy code đó rồi so output với "answer" để phát hiện đáp án AI viết sai.
Ngoài ra kiểm tra thư viện cài trong sandbox có đúng "version" mà plan yêu cầu không.

Cách gọi từ code của nhóm:
    from sandbox import verify_plan
    result = verify_plan(plan_dict)
    result["plan"]    # plan đã cập nhật "verified"
    result["report"]  # báo cáo chi tiết
"""
import copy                                  # deepcopy: sao chép plan, không sửa bản gốc
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor   # chạy nhiều bài song song cho nhanh
from pathlib import Path

from . import config
from .checker import check_example, normalize
from .languages import detect_language, get_language
from .runner import run_code

# Tìm khối code trong câu hỏi: ```python ... ``` hoặc ``` ... ```
CODE_BLOCK = re.compile(r"```[a-zA-Z+]*\n(.*?)```", re.DOTALL)


# ------------------------------------------------------------------ duyệt plan
def iter_lessons(plan: dict):
    """Lần lượt trả về (chương, bài) cho mọi bài có code_example."""
    for chapter in plan.get("chapters", []):
        for lesson in chapter.get("lessons", []):
            if isinstance(lesson.get("code_example"), str):
                yield chapter, lesson


def lesson_language(plan: dict, chapter: dict, lesson: dict, default: str | None):
    """Ngôn ngữ của bài: ưu tiên lesson -> chapter -> plan -> tham số -> tự đoán từ code.

    Trả về (tên_ngôn_ngữ, có_phải_đoán_không).
    """
    for source in (lesson, chapter, plan):
        if source.get("language"):
            return get_language(source["language"]).name, False
    if default:
        return get_language(default).name, False
    return detect_language(lesson["code_example"]), True


# --------------------------------------------------------- kiểm tra phiên bản
def installed_version(library: str) -> str | None:
    """Hỏi python của sandbox xem thư viện `library` đang cài phiên bản nào (chỉ cho Python)."""
    script = "import importlib.metadata as m, sys; print(m.version(sys.argv[1]))"
    try:
        r = subprocess.run([config.PYTHON, "-c", script, library],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() or None          # rỗng = chưa cài


def check_environment(plan: dict, languages: set[str]) -> dict:
    """So phiên bản thư viện trong sandbox với "version" của plan."""
    library, required = plan.get("library"), plan.get("version")
    if "python" not in languages or not library:
        return {"checked": False, "note": "Chỉ kiểm tra tự động được thư viện Python"}
    installed = installed_version(library)
    return {
        "checked": True,
        "library": library,
        "required": required,
        "installed": installed,             # None = sandbox chưa cài thư viện này
        "ok": installed is not None and (required is None or installed == required),
    }


# ------------------------------------------------------------ kiểm tra quiz
def check_quiz(lesson: dict, language: str) -> list[dict]:
    """Chạy code trong các câu quiz "code_output" và so với "answer" (chỉ báo cáo)."""
    results = []
    for i, q in enumerate(lesson.get("quiz", [])):
        if q.get("type") != "code_output":
            continue
        m = CODE_BLOCK.search(q.get("q", ""))
        if not m:                            # câu hỏi không có khối code => bỏ qua
            continue
        r = run_code(m.group(1), language)
        if r.status != "ok":
            status = "error"                 # code trong câu hỏi chạy lỗi
        elif normalize(r.stdout) == normalize(str(q.get("answer", ""))):
            status = "match"                 # đáp án khớp với output thật
        else:
            status = "mismatch"              # đáp án AI ghi KHÁC output thật
        results.append({
            "quiz_index": i,
            "status": status,
            "answer": q.get("answer"),
            "actual_output": r.stdout.strip(),
            "error": r.stderr.strip()[-500:] if status == "error" else None,
        })
    return results


# ------------------------------------------------------------------ hàm chính
def verify_plan(plan: dict, *, language: str | None = None, quiz: bool = True,
                workers: int | None = None) -> dict:
    """Kiểm tra toàn bộ plan.

    plan     : dict đọc từ JSON của planner
    language : ngôn ngữ mặc định nếu plan không ghi (None = tự đoán từ code)
    quiz     : True = kiểm tra thêm các câu quiz code_output
    workers  : số bài chạy song song (mặc định SANDBOX_WORKERS trong .env)
    Trả về {"plan": plan_đã_cập_nhật_verified, "report": báo_cáo}
    """
    plan = copy.deepcopy(plan)               # không sửa dict người gọi truyền vào
    jobs = []                                # danh sách (chương, bài, ngôn ngữ, đoán?)
    for chapter, lesson in iter_lessons(plan):
        lang, guessed = lesson_language(plan, chapter, lesson, language)
        jobs.append((chapter, lesson, lang, guessed))

    def run_one(job):
        """Kiểm tra 1 bài: chạy code_example (+ quiz)."""
        chapter, lesson, lang, guessed = job
        result = check_example(lesson["code_example"], lang)
        return {
            "chapter_id": chapter.get("id"),
            "lesson_id": lesson.get("id"),
            "title": lesson.get("title"),
            "language": lang,
            "language_guessed": guessed,     # True = plan không ghi language, sandbox tự đoán
            "passed": result["passed"],
            "status": result["status"],
            "time": round(result["time"], 3),
            "stdout": result["stdout"],
            "stderr": result["stderr"],
            "quiz_checks": check_quiz(lesson, lang) if quiz else [],
        }

    # Chạy song song; map giữ nguyên thứ tự bài như trong plan
    with ThreadPoolExecutor(max_workers=workers or config.WORKERS) as pool:
        items = list(pool.map(run_one, jobs))

    for (chapter, lesson, _, _), item in zip(jobs, items):
        lesson["verified"] = item["passed"]  # ghi kết quả vào đúng trường "verified" của plan

    quiz_all = [q for it in items for q in it["quiz_checks"]]
    passed = sum(it["passed"] for it in items)
    report = {
        "library": plan.get("library"),
        "version": plan.get("version"),
        "environment": check_environment(plan, {j[2] for j in jobs}),
        "lessons_total": len(items),
        "lessons_passed": passed,
        "lessons_failed": len(items) - passed,
        "quiz_checked": len(quiz_all),
        "quiz_mismatch": sum(q["status"] == "mismatch" for q in quiz_all),
        "quiz_error": sum(q["status"] == "error" for q in quiz_all),
        "items": items,
    }
    return {"plan": plan, "report": report}


def verify_plan_file(plan_path: str, out_plan: str | None = None,
                     out_report: str | None = None, **kwargs) -> dict:
    """Giống verify_plan nhưng đọc/ghi file. kwargs truyền thẳng sang verify_plan."""
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    result = verify_plan(plan, **kwargs)
    for path, data in ((out_plan, result["plan"]), (out_report, result["report"])):
        if path:
            Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
    return result
