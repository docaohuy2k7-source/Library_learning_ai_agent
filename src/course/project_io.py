"""course/project_io.py - định dạng mini-project: mentor tải lên, xuất ra để sửa, và AI soạn bản nháp.

Một định dạng duy nhất (cùng schema với MiniProject trong models.py) cho cả ba đường vào:
  1. mentor tải JSON (project.json)         -> project_from_dict
  2. mentor tải thư mục nén .zip             -> import_project(bytes)
  3. AI soạn nháp (trả đúng JSON như trên)   -> draft_project
Kiểm tra nội dung (test, đề, đường dẫn) vẫn do project.validate_mini_project làm.

Cấu trúc .zip:
  project.json      siêu dữ liệu: title, estimated_minutes, allowed_apis, tests (ghi đè weight/hidden/description/name theo id)
  statement.md      đề bài              starter.py        code khởi đầu        solution.py   lời giải mẫu (nội bộ)
  data/...          file dữ liệu đi kèm đề (đường dẫn được cắt tiền tố data/)
  tests/01.in + 01.out   test io (stdin, expected_stdout)       tests/test_x.py   test pytest
"""
from __future__ import annotations

import io
import json
import re
import zipfile

from learning_path import Issue

from . import project as proj
from .models import Course, MiniProject, ProjectFile, TestCase

MAX_FILES, MAX_FILE_BYTES, MAX_TOTAL_BYTES = 60, 500_000, 2_000_000
_TEST_KEYS = {"id", "name", "kind", "code", "stdin", "expected_stdout", "description", "weight", "hidden"}


class ProjectFormatError(ValueError):
    """File mentor tải lên sai định dạng; message hiển thị được cho mentor."""


def _str(v, field: str) -> str:
    if not isinstance(v, str):
        raise ProjectFormatError(f"'{field}' phải là chuỗi.")
    return v


# ---------- dict <-> MiniProject ----------

def project_from_dict(d: dict) -> MiniProject:
    if not isinstance(d, dict):
        raise ProjectFormatError("Nội dung mini-project phải là một object JSON.")
    try:
        tests = []
        for i, t in enumerate(d.get("tests", []), 1):
            if not isinstance(t, dict):
                raise ProjectFormatError(f"Test thứ {i} phải là object.")
            if set(t) - _TEST_KEYS:
                raise ProjectFormatError(f"Test thứ {i} có trường lạ: {sorted(set(t) - _TEST_KEYS)}.")
            tests.append(TestCase(
                id=str(t.get("id") or f"t{i}"), name=str(t.get("name") or f"Test {i}"), kind=t.get("kind", "io"),
                code=_str(t.get("code", ""), "code"), stdin=_str(t.get("stdin", ""), "stdin"),
                expected_stdout=_str(t.get("expected_stdout", ""), "expected_stdout"),
                description=_str(t.get("description", ""), "description"),
                weight=int(t.get("weight", 1)), hidden=bool(t.get("hidden", False))))
        files = [ProjectFile(_str(f["path"], "path"), _str(f["content"], "content")) for f in d.get("files", [])]
        return MiniProject(
            title=_str(d.get("title", ""), "title"), statement=_str(d.get("statement", ""), "statement"),
            starter_code=_str(d.get("starter_code", ""), "starter_code"), files=files, test_cases=tests,
            allowed_apis=[_str(a, "allowed_apis") for a in d.get("allowed_apis", [])],
            reference_solution=_str(d.get("reference_solution", ""), "reference_solution"),
            estimated_minutes=int(d.get("estimated_minutes", 240)))
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, ProjectFormatError):
            raise
        raise ProjectFormatError(f"Sai định dạng mini-project: {exc!r}") from exc


def project_to_dict(mp: MiniProject, include_solution: bool = True) -> dict:
    """Xuất ra để mentor tải về sửa (include_solution=False nếu muốn gửi đi nơi khác)."""
    return {"title": mp.title, "statement": mp.statement, "starter_code": mp.starter_code,
            "files": [{"path": f.path, "content": f.content} for f in mp.files],
            "tests": [{"id": t.id, "name": t.name, "kind": t.kind, "code": t.code, "stdin": t.stdin,
                       "expected_stdout": t.expected_stdout, "description": t.description,
                       "weight": t.weight, "hidden": t.hidden} for t in mp.test_cases],
            "allowed_apis": list(mp.allowed_apis), "estimated_minutes": mp.estimated_minutes,
            "reference_solution": mp.reference_solution if include_solution else ""}


# ---------- .zip -> dict ----------

def _zip_to_dict(data: bytes) -> tuple[dict, list[str]]:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ProjectFormatError("Không đọc được file zip.") from exc
    infos = [i for i in zf.infolist() if not i.is_dir()]
    if len(infos) > MAX_FILES or sum(i.file_size for i in infos) > MAX_TOTAL_BYTES:
        raise ProjectFormatError(f"Gói quá lớn (tối đa {MAX_FILES} file, {MAX_TOTAL_BYTES // 1000} KB).")
    files: dict[str, str] = {}
    for i in infos:
        p = i.filename
        if p.startswith("/") or "\\" in p or ".." in p.split("/"):
            raise ProjectFormatError(f"Đường dẫn không an toàn trong zip: '{p}'.")
        if i.file_size > MAX_FILE_BYTES:
            raise ProjectFormatError(f"File '{p}' quá lớn.")
        try:
            files[p] = zf.read(i).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ProjectFormatError(f"File '{p}' không phải văn bản UTF-8.") from exc
    try:
        d = json.loads(files.pop("project.json", "{}"))
    except json.JSONDecodeError as exc:
        raise ProjectFormatError(f"project.json lỗi cú pháp (dòng {exc.lineno}).") from exc
    if not isinstance(d, dict):
        raise ProjectFormatError("project.json phải là một object.")
    used: set[str] = set()
    for key, pattern in (("statement", r"statement\.md"), ("starter_code", r"starter\.\w+"),
                         ("reference_solution", r"solution\.\w+")):
        name = next((p for p in sorted(files) if re.fullmatch(pattern, p)), None)
        if name:
            d[key] = files[name]
            used.add(name)
    over = {t.get("id"): t for t in d.pop("tests", []) if isinstance(t, dict)}
    tests = []
    for p in sorted(files):
        if m := re.fullmatch(r"tests/([\w\-]+)\.in", p):
            out = f"tests/{m[1]}.out"
            if out not in files:
                raise ProjectFormatError(f"Test '{m[1]}' có file .in nhưng thiếu file .out.")
            tests.append({"id": m[1], "kind": "io", "stdin": files[p], "expected_stdout": files[out]})
            used |= {p, out}
        elif m := re.fullmatch(r"tests/([\w\-]+)\.py", p):
            tests.append({"id": m[1], "kind": "pytest", "code": files[p]})
            used.add(p)
    for t in tests:
        t.update(over.get(t["id"], {}))
    d["tests"] = tests
    d["files"] = [{"path": p[5:], "content": c} for p, c in files.items() if p.startswith("data/")]
    used |= {p for p in files if p.startswith("data/")}
    return d, sorted(set(files) - used)


def import_project(data: bytes | dict) -> tuple[MiniProject, list[Issue]]:
    """Điểm vào cho mentor: nhận zip (bytes) hoặc dict JSON. Trả (mini-project, vấn đề cần xem).
    Sai định dạng thì raise ProjectFormatError. Chưa lưu vào khóa: gọi service.set_mini_project(...) sau."""
    ignored: list[str] = []
    if isinstance(data, (bytes, bytearray)):
        data, ignored = _zip_to_dict(bytes(data))
    mp = project_from_dict(data)
    issues = proj.validate_mini_project(mp)
    if ignored:
        issues.append(Issue("warning", "upload_ignored", f"Các file sau không được dùng: {', '.join(ignored)}."))
    return mp, issues


# ---------- AI soạn bản nháp (khi mentor chưa có mini-project) ----------

DRAFT_PROMPT = """Bạn soạn bản NHÁP mini-project cho khóa học thư viện {library} {version} ({language}), trình độ {level}.
Người học đã học các API: {apis}. Đề chỉ được dùng các API này, không bịa hàm không có trong thư viện.
Quy tắc: làm xong trong khoảng {minutes} phút; chương trình đọc stdin và in kết quả ra stdout; mỗi test có stdin và
expected_stdout chính xác (kind="io"); có test cơ bản (hidden=false) và test biên (hidden=true); mọi test có description;
kèm reference_solution chạy đúng mọi test.
Trả về DUY NHẤT một JSON: {{"title":str,"statement":str,"starter_code":str,"files":[{{"path":str,"content":str}}],
"tests":[{{"name":str,"kind":"io","stdin":str,"expected_stdout":str,"description":str,"weight":int,"hidden":bool}}],
"allowed_apis":[str],"reference_solution":str,"estimated_minutes":int}}"""


def _json_from(text: str) -> dict:
    text = re.sub(r"(?s)<think>.*?</think>", "", text)
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b <= a:
        raise ValueError("Câu trả lời không có JSON.")
    return json.loads(text[a:b + 1])


def draft_project(course: Course, chat, retries: int = 1) -> tuple[MiniProject, list[Issue]]:
    """chat(prompt) -> str (vd FitClient.chat). Không tự lưu: mentor sửa rồi mới set_mini_project, sau đó chạy
    validate_tests_against_reference (lời giải mẫu phải qua mọi test) trước khi xuất bản."""
    apis = course.mini_project.allowed_apis or [i.name for i in course.api_items[:8]]
    prompt = DRAFT_PROMPT.format(library=course.library, version=course.version, language=course.language,
                                 level=course.level, apis=", ".join(apis) or "(chưa có)",
                                 minutes=min(240, course.target_minutes // 4))
    last = ""
    for _ in range(retries + 1):
        try:
            d = _json_from(chat(prompt))
            d.setdefault("allowed_apis", apis)
            for i, t in enumerate(d.get("tests", []), 1):
                if isinstance(t, dict):
                    t.setdefault("id", f"t{i}")
            mp = project_from_dict(d)
            return mp, proj.validate_mini_project(mp) + [Issue(
                "warning", "project_ai_draft", "Bản nháp do AI soạn: mentor cần kiểm tra và chạy lời giải mẫu qua sandbox.")]
        except (ValueError, ProjectFormatError) as exc:
            last = str(exc)
    raise ProjectFormatError(f"AI không soạn được mini-project hợp lệ: {last}")
