"""Dòng lệnh:

  python -m sandbox plan    plan.json --out-plan plan_verified.json --report report.json
  python -m sandbox submit  examples/exercise_example.json my_code.py
  python -m sandbox run     my_code.cpp --lang c++
  python -m sandbox serve   --port 8000        (máy chủ POST /run cho app)
  python -m sandbox project request.json       (chấm thử 1 request /run từ file, không cần máy chủ)
"""
import argparse                              # argparse: đọc tham số dòng lệnh
import json
import sys
from pathlib import Path

from .checker import check_submission
from .planner_check import verify_plan_file
from .runner import run_code

EXT_TO_LANG = {".py": "python", ".java": "java", ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp"}


def main() -> int:
    parser = argparse.ArgumentParser(prog="sandbox")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("plan", help="kiểm tra mọi code_example trong file JSON của planner")
    p.add_argument("plan_json")
    p.add_argument("--out-plan", help="file ghi plan đã cập nhật verified")
    p.add_argument("--report", help="file ghi báo cáo chi tiết")
    p.add_argument("--lang", help="ngôn ngữ mặc định nếu plan không ghi")
    p.add_argument("--no-quiz", action="store_true", help="không kiểm tra quiz code_output")

    s = sub.add_parser("submit", help="chấm code người học theo file bài tập")
    s.add_argument("exercise_json")
    s.add_argument("code_file")

    r = sub.add_parser("run", help="chạy thử 1 file code")
    r.add_argument("code_file")
    r.add_argument("--lang", help="python / java / c++ (mặc định đoán theo đuôi file)")
    r.add_argument("--stdin", default="", help="dữ liệu nhập")

    v = sub.add_parser("serve", help="chạy máy chủ HTTP (POST /run) cho app dùng")
    v.add_argument("--host", help="mặc định SANDBOX_HOST hoặc 127.0.0.1")
    v.add_argument("--port", type=int, help="mặc định SANDBOX_PORT hoặc 8000")

    j = sub.add_parser("project", help="chấm thử 1 request JSON giống body của POST /run")
    j.add_argument("request_json")

    args = parser.parse_args()

    if args.cmd == "serve":
        from .server import serve
        serve(args.host, args.port)
        return 0
    if args.cmd == "project":
        from .project_runner import run_project
        result = run_project(json.loads(Path(args.request_json).read_text(encoding="utf-8")))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["status"] == "ok" and all(t["passed"] for t in result["tests"]) else 1

    if args.cmd == "plan":
        report = verify_plan_file(args.plan_json, args.out_plan, args.report,
                                  language=args.lang, quiz=not args.no_quiz)["report"]
        result = {k: v for k, v in report.items() if k != "items"}   # in bản tóm tắt
        result["failed_lessons"] = [it["lesson_id"] for it in report["items"] if not it["passed"]]
        ok = report["lessons_failed"] == 0
    elif args.cmd == "submit":
        ex = json.loads(Path(args.exercise_json).read_text(encoding="utf-8"))
        code = Path(args.code_file).read_text(encoding="utf-8")
        result = check_submission(code, ex["language"], ex["tests"], ex.get("build_flags"))
        ok = result["verdict"] == "accepted"
    else:
        path = Path(args.code_file)
        lang = args.lang or EXT_TO_LANG.get(path.suffix, "")
        result = run_code(path.read_text(encoding="utf-8"), lang, stdin=args.stdin).to_dict()
        ok = result["status"] == "ok"

    print(json.dumps(result, ensure_ascii=False, indent=2))   # in kết quả dạng JSON
    return 0 if ok else 1                                      # mã thoát 0 = đạt


if __name__ == "__main__":
    sys.exit(main())
