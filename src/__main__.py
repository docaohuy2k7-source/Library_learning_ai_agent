"""Dòng lệnh:

  python -m sandbox plan    plan.json --out-plan plan_verified.json --report report.json
  python -m sandbox submit  examples/exercise_example.json my_code.py
  python -m sandbox run     my_code.cpp --lang c++
  python -m sandbox env create pandas 2.2.2 [--python 3.12] [--extra "numpy<2.1"]
  python -m sandbox env prepare plan.json      # tạo môi trường đúng như plan yêu cầu
  python -m sandbox env list
  python -m sandbox env remove pandas-2.2.2
"""
import argparse                              # argparse: đọc tham số dòng lệnh
import json
import sys
from pathlib import Path

from .checker import check_submission
from .envmanager import EnvError, EnvSpec, ensure_env, list_envs, remove_env
from .planner_check import verify_plan_file
from .runner import run_code

EXT_TO_LANG = {".py": "python", ".java": "java", ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp"}


def _env_command(args) -> int:
    """Các lệnh con của `python -m sandbox env ...`."""
    try:
        if args.env_cmd == "list":
            result = list_envs()
            ok = True
        elif args.env_cmd == "remove":
            ok = remove_env(args.name)
            result = {"removed": ok, "name": args.name}
        else:
            if args.env_cmd == "create":
                spec = EnvSpec.create(args.library, args.version, args.python, args.extra)
            else:
                spec = EnvSpec.from_plan(json.loads(Path(args.plan_json).read_text(encoding="utf-8")))
                if spec is None:
                    print(json.dumps({"ok": True, "note": "Plan không yêu cầu tạo môi trường"},
                                     ensure_ascii=False, indent=2))
                    return 0
            result = ensure_env(spec, force=getattr(args, "force", False))
            result.pop("packages", None)          # danh sách gói dài, xem trong meta.json
            ok = result["ok"]
    except EnvError as e:
        result, ok = {"ok": False, "error": str(e)}, False
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(prog="sandbox")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("plan", help="kiểm tra mọi code_example trong file JSON của planner")
    p.add_argument("plan_json")
    p.add_argument("--out-plan", help="file ghi plan đã cập nhật verified")
    p.add_argument("--report", help="file ghi báo cáo chi tiết")
    p.add_argument("--lang", help="ngôn ngữ mặc định nếu plan không ghi")
    p.add_argument("--no-quiz", action="store_true", help="không kiểm tra quiz code_output")
    p.add_argument("--no-env", action="store_true",
                   help="không tự tạo môi trường, dùng SANDBOX_PYTHON như cũ")

    e = sub.add_parser("env", help="quản lý môi trường (venv) theo từng thư viện")
    esub = e.add_subparsers(dest="env_cmd", required=True)
    ec = esub.add_parser("create", help="tạo môi trường cho 1 thư viện + phiên bản")
    ec.add_argument("library")
    ec.add_argument("version", nargs="?", help="vd 2.2.2 (bỏ trống = mới nhất)")
    ec.add_argument("--python", help="phiên bản Python, vd 3.12 (bỏ trống = tự chọn)")
    ec.add_argument("--extra", action="append", default=[], help="gói phụ, dùng nhiều lần")
    ec.add_argument("--force", action="store_true", help="xoá và tạo lại")
    ep = esub.add_parser("prepare", help="tạo môi trường theo file plan JSON")
    ep.add_argument("plan_json")
    esub.add_parser("list", help="liệt kê các môi trường đã tạo")
    er = esub.add_parser("remove", help="xoá một môi trường")
    er.add_argument("name")

    s = sub.add_parser("submit", help="chấm code người học theo file bài tập")
    s.add_argument("exercise_json")
    s.add_argument("code_file")

    r = sub.add_parser("run", help="chạy thử 1 file code")
    r.add_argument("code_file")
    r.add_argument("--lang", help="python / java / c++ (mặc định đoán theo đuôi file)")
    r.add_argument("--stdin", default="", help="dữ liệu nhập")

    args = parser.parse_args()

    if args.cmd == "env":
        return _env_command(args)

    if args.cmd == "plan":
        report = verify_plan_file(args.plan_json, args.out_plan, args.report,
                                  language=args.lang, quiz=not args.no_quiz,
                                  env=False if args.no_env else None)["report"]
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
