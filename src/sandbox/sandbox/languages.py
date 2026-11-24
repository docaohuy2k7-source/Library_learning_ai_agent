"""Cách biên dịch và chạy từng ngôn ngữ: Python, Java, C++.

Mỗi ngôn ngữ được mô tả bằng một đối tượng Language. Muốn thêm ngôn ngữ
mới (vd JavaScript) chỉ cần thêm một Language vào bảng LANGUAGES.
Trong lệnh có các chỗ trống sẽ được điền lúc chạy:
  {src} = tên file code   {exe} = tên file chạy được (C++)
  {cls} = tên class Java  {mem} = RAM tối đa (MB)
  {python} = python của môi trường (venv theo thư viện, hoặc SANDBOX_PYTHON)
"""
import re                                   # re: biểu thức chính quy, dùng tìm tên class Java
from dataclasses import dataclass           # dataclass: tạo class chứa dữ liệu ngắn gọn

from . import config                        # config.PYTHON: python của môi trường sandbox


@dataclass(frozen=True)                     # frozen=True: tạo xong không sửa được
class Language:
    name: str                               # tên chuẩn: "python" / "java" / "cpp"
    compile_cmd: list[str] | None           # lệnh biên dịch; None = không cần biên dịch
    run_cmd: list[str]                      # lệnh chạy chương trình
    limit_memory: bool = True               # có giới hạn RAM bằng hệ điều hành không

    def source_name(self, code: str) -> str:
        """Tên file phải lưu code vào."""
        if self.name == "python":
            return "main.py"
        if self.name == "cpp":
            return "main.cpp"
        # Java bắt buộc: tên file = tên public class. Tìm "public class Xxx" trong code.
        m = re.search(r"public\s+(?:final\s+|abstract\s+)*class\s+(\w+)", code)
        return (m.group(1) if m else "Main") + ".java"   # không thấy thì mặc định Main.java


LANGUAGES = {
    "python": Language(
        name="python",
        compile_cmd=None,                               # Python thông dịch, không biên dịch
        run_cmd=["{python}", "-I", "{src}"],            # -I: bỏ qua biến môi trường PYTHON*
    ),
    "cpp": Language(
        name="cpp",
        compile_cmd=["g++", "-std=c++17", "-O2", "{src}", "-o", "{exe}"],  # cờ thư viện thêm vào cuối
        run_cmd=["./{exe}"],
    ),
    "java": Language(
        name="java",
        compile_cmd=["javac", "-encoding", "UTF-8", "{src}"],
        # Java tự giữ trước nhiều RAM ảo nên không giới hạn bằng hệ điều hành
        # mà giới hạn bằng cờ -Xmx của chính JVM.
        run_cmd=["java", "-Xmx{mem}m", "-Xss64m", "{cls}"],
        limit_memory=False,
    ),
}

# Các cách viết khác nhau mà planner có thể dùng -> tên chuẩn
ALIASES = {
    "py": "python", "python3": "python",
    "c++": "cpp", "cxx": "cpp", "cc": "cpp",
}


def detect_language(code: str) -> str:
    """Đoán ngôn ngữ từ nội dung code (dùng khi planner không ghi "language")."""
    if re.search(r'^\s*#\s*include\s*[<"]', code, re.MULTILINE):
        return "cpp"                         # có #include <...> => C++
    if re.search(r"\bpublic\s+(?:final\s+)?class\b|System\.out\.", code):
        return "java"                        # có public class / System.out => Java
    return "python"                          # còn lại coi là Python


def get_language(name: str) -> Language:
    """Nhận tên ngôn ngữ (bất kể hoa/thường, "C++" hay "cpp") và trả về Language."""
    key = (name or "").strip().lower()       # "C++ " -> "c++"
    key = ALIASES.get(key, key)              # "c++" -> "cpp"
    if key not in LANGUAGES:
        raise ValueError(f"Ngôn ngữ chưa hỗ trợ: {name!r}. Hỗ trợ: python, java, c++")
    return LANGUAGES[key]
