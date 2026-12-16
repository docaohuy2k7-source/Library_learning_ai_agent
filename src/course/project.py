"""Mini-project do mentor soạn: kiểm tra test case, bản cho người học, chuyển sang ProjectSpec của sandbox."""
from __future__ import annotations

import ast
import re

from learning_path import Issue, Lesson
from learning_path.feedback import ProjectSpec

from .models import Course, EnvSetup, MiniProject, TestCase, tests_fingerprint

TEST_KINDS = ("pytest", "io")
_SAFE_PATH = re.compile(r"^[\w][\w.\-]*(/[\w][\w.\-]*)*$")


def validate_test_case(t: TestCase) -> list[Issue]:
    out: list[Issue] = []
    err = lambda code, msg: out.append(Issue("error", code, f"Test '{t.id}': {msg}", t.id))
    if not t.id.strip() or not t.name.strip():
        err("test_missing_name", "cần có id và tên.")
    if t.kind not in TEST_KINDS:
        err("test_kind", f"kind phải là một trong {TEST_KINDS}.")
    if t.weight < 1:
        err("test_weight", "trọng số phải từ 1 trở lên.")
    if t.kind == "pytest":
        try:                                                     # chỉ phân tích cú pháp, KHÔNG chạy code
            tree = ast.parse(t.code)
        except SyntaxError as e:
            err("test_syntax", f"code pytest lỗi cú pháp (dòng {e.lineno}).")
        else:
            if not any(isinstance(n, ast.FunctionDef) and n.name.startswith("test_") for n in ast.walk(tree)):
                err("test_no_function", "code pytest phải định nghĩa ít nhất một hàm test_*.")
    elif t.kind == "io" and not t.expected_stdout.strip():
        err("test_io_expected", "test io cần expected_stdout.")
    return out


def validate_mini_project(mp: MiniProject) -> list[Issue]:
    """error = chặn publish."""
    out: list[Issue] = []
    if not mp.title.strip() or not mp.statement.strip():
        out.append(Issue("error", "project_statement", "Mini-project cần tiêu đề và đề bài."))
    if not mp.test_cases:
        out.append(Issue("error", "project_no_tests", "Mini-project cần ít nhất một test case để chấm bài."))
    ids = [t.id for t in mp.test_cases]
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        out.append(Issue("error", "test_duplicate_id", f"Test id '{dup}' bị trùng.", dup))
    for t in mp.test_cases:
        out += validate_test_case(t)
    for f in mp.files:
        if not _SAFE_PATH.match(f.path) or ".." in f.path.split("/"):
            out.append(Issue("error", "project_file_path", f"Đường dẫn file mẫu không hợp lệ: '{f.path}'.", f.path))
    if not mp.starter_code.strip():
        out.append(Issue("warning", "project_no_starter", "Chưa có starter code."))
    if not mp.reference_solution.strip():
        out.append(Issue("warning", "project_no_reference",
                         "Chưa có lời giải mẫu: không thể kiểm tra test case có đúng không, "
                         "và AI không có mốc để tránh lộ đáp án khi gợi ý."))
    if mp.test_cases and all(t.hidden for t in mp.test_cases):
        out.append(Issue("warning", "project_all_hidden", "Mọi test đều ẩn: người học khó biết cần làm gì."))
    return out


def validate_env(env: EnvSetup, course: Course) -> list[Issue]:
    out: list[Issue] = []
    if not env.install_commands and not env.steps_md.strip():
        out.append(Issue("error", "env_empty", "Chưa có hướng dẫn cài môi trường (lệnh cài hoặc các bước)."))
    if not env.verify_command.strip():
        out.append(Issue("warning", "env_no_verify", "Chưa có lệnh kiểm tra môi trường."))
    lib = course.library.lower()
    pinned = [p for p in env.packages if p.lower().replace("_", "-").startswith(lib.replace("_", "-") + "==")]
    if env.packages and not any(p.endswith("==" + course.version) for p in pinned):
        out.append(Issue("warning", "env_version",
                         f"Gói cài đặt chưa ghim đúng {course.library}=={course.version}; người học có thể học sai phiên bản."))
    return out


def default_env(course: Course) -> EnvSetup:
    """Bản nháp để mentor sửa. Xác định, không dùng LLM, nên không bịa lệnh."""
    lib, ver, lang = course.library, course.version, course.language.lower()
    if lang == "python":
        return EnvSetup(
            language="Python", runtime="Python 3.10+", packages=[f"{lib}=={ver}"],
            install_commands=["python -m venv .venv", "source .venv/bin/activate   # Windows: .venv\\Scripts\\activate",
                              f"pip install {lib}=={ver}"],
            verify_command=f'python -c "import {lib}; print({lib}.__version__)"',
            steps_md=f"Dùng đúng phiên bản {ver} để bài học và test khớp với khóa.")
    if lang in ("javascript", "typescript"):
        return EnvSetup(language="JavaScript", runtime="Node.js 18+", packages=[f"{lib}@{ver}"],
                        install_commands=["npm init -y", f"npm install {lib}@{ver}"],
                        verify_command=f'node -e "console.log(require(\'{lib}/package.json\').version)"')
    if lang in ("c++", "cpp"):
        return EnvSetup(language="C++", runtime="g++ 11+ (C++17) và CMake 3.20+", packages=[f"{lib} {ver}"],
                        install_commands=["git clone https://github.com/microsoft/vcpkg.git", "./vcpkg/bootstrap-vcpkg.sh",
                                          f"./vcpkg/vcpkg install {lib}"],
                        verify_command="g++ --version && cmake --version",
                        steps_md=f"Cần đúng phiên bản {ver} của {lib}: nếu vcpkg có bản khác, ghim phiên bản bằng manifest (vcpkg.json, trường overrides) "
                                 "hoặc build từ mã nguồn đúng tag trong mục Tài liệu.")
    if lang == "java":
        return EnvSetup(language="Java", runtime="JDK 17+", packages=[f"{lib}:{ver}"],
                        install_commands=["mvn -v"], verify_command="java -version && mvn -v",
                        steps_md=f"Thêm {lib} phiên bản {ver} vào pom.xml (hoặc build.gradle) rồi chạy mvn compile.")
    return EnvSetup(language=course.language, packages=[f"{lib} {ver}"],
                    steps_md=f"Cài trình biên dịch / runtime của {course.language}, rồi cài {lib} phiên bản {ver} theo tài liệu chính thức trong mục Tài liệu của khóa.")


ENV_LESSON_ID = "L0"


def env_lesson(course: Course) -> Lesson:
    """Bài 0: dạy người học dựng môi trường trên máy mình. Dựng xác định từ EnvSetup (KHÔNG dùng LLM) nên không bịa lệnh cài."""
    env, lib, ver = course.env, course.library, course.version
    steps = [f"Bài này giúp bạn chuẩn bị máy để học khóa {course.title} ({lib} {ver}). "
             "Hệ thống đã tự dựng sẵn môi trường chấm bài trên sandbox với đúng phiên bản này, nên bạn chạy được bài thực hành ngay trên web. "
             "Làm theo các bước dưới đây nếu bạn muốn chạy code trên máy mình (cần khi nộp mini-project bằng file)."]
    n = 1
    if env.runtime:
        steps.append(f"Bước {n}. Chuẩn bị runtime: cài {env.runtime} nếu máy chưa có.")
        n += 1
    if env.install_commands:
        steps.append(f"Bước {n}. Cài thư viện đúng phiên bản. Chạy lần lượt các lệnh sau trong terminal, tại thư mục dự án của bạn:\n\n```\n"
                     + "\n".join(env.install_commands) + "\n```")
        n += 1
    elif env.packages:
        steps.append(f"Bước {n}. Cài thư viện đúng phiên bản: " + ", ".join(env.packages) + ".")
        n += 1
    if env.verify_command:
        steps.append(f"Bước {n}. Kiểm tra. Chạy lệnh dưới đây, kết quả phải cho thấy đúng phiên bản {ver}:\n\n```\n{env.verify_command}\n```")
        n += 1
    if env.steps_md.strip():
        steps.append("Lưu ý thêm: " + env.steps_md.strip())
    steps.append("Khi xong, sang Bài 1. Mini-project cuối khóa nộp được bằng file chạy từ máy bạn, không bắt buộc gõ trên web.")
    return Lesson(id=ENV_LESSON_ID, title="Bài 0: Chuẩn bị môi trường", api_names=[], minutes=15,
                  explanation="\n\n".join(steps), code_example="\n".join(env.install_commands), quiz=[], exercises=[], verified=False)


# ---------- Bản cho người học / cho sandbox ----------

def public_view(course: Course) -> dict:
    """Những gì người học được thấy. Không có lời giải mẫu; test ẩn không lộ code."""
    mp = course.mini_project
    return {
        "title": mp.title, "statement": mp.statement, "starter_code": mp.starter_code,
        "files": [{"path": f.path, "content": f.content} for f in mp.files],
        "estimated_minutes": mp.estimated_minutes,
        "allowed_apis": list(mp.allowed_apis),
        "attachments": [{"id": a.id, "name": a.name, "size": a.size, "role": a.role} for a in mp.attachments],
        "tests": [{"id": t.id, "name": t.name, "description": t.description, "weight": t.weight,
                   "hidden": t.hidden, **({} if t.hidden else
                                          {"kind": t.kind, "code": t.code, "stdin": t.stdin,
                                           "expected_stdout": t.expected_stdout})}
                  for t in mp.test_cases],
    }


def to_spec(course: Course) -> ProjectSpec:
    mp = course.mini_project
    docs = []
    for api in mp.allowed_apis:
        ctx = course.api_context.get(api)
        for e in (ctx.excerpts if ctx else []):
            if e.get("excerpt") and e.get("url"):
                docs.append({"api": api, "excerpt": e["excerpt"], "url": e["url"]})
                break
    env = course.env
    return ProjectSpec(
        title=mp.title, statement=mp.statement, tests_id=f"{course.id}-{tests_fingerprint(course)}",
        library=course.library, version=course.version, allowed_apis=list(mp.allowed_apis),
        doc_excerpts=docs, reference_solution=mp.reference_solution,
        tests=[{"id": t.id, "name": t.name, "kind": t.kind, "code": t.code, "stdin": t.stdin,
                "expected_stdout": t.expected_stdout, "weight": t.weight} for t in mp.test_cases],
        files=[{"path": f.path, "content": f.content} for f in mp.files],
        environment={"runtime": env.runtime, "packages": list(env.packages)})
