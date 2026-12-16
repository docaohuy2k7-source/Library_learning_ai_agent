"""MÔI TRƯỜNG THƯ VIỆN: chọn Python đúng phiên bản thư viện mà bài học/test yêu cầu.

Bài của mentor ghi rõ thư viện + phiên bản (vd pandas 2.2.2). Chấm bài bằng phiên bản khác sẽ cho
phản hồi sai (hàm đã đổi tên/đổi hành vi), nên sandbox:
  1. tìm venv riêng  envs/<thư-viện>-<phiên-bản>/bin/python   (xem README để tạo);
  2. nếu không có thì dùng SANDBOX_PYTHON, nhưng phải KIỂM TRA phiên bản đang cài có khớp không;
  3. không khớp => mặc định từ chối chạy (SANDBOX_STRICT_VERSION=1) kèm lời giải thích rõ ràng.
"""
import json
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import config

_PIN = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9_.\-]*)\s*(?:==|\s)\s*v?([0-9][\w.\-+]*)\s*$")   # "pandas==2.2.2" / "pandas 2.2.2"
_ONLY_EQ = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9_.\-]*)\s*==\s*v?([0-9][\w.\-+]*)\s*$")

_SCRIPT = """
import sys, json, importlib.metadata as m
out = {"_stdlib": sorted(getattr(sys, "stdlib_module_names", [])), "_py": "%d.%d" % sys.version_info[:2]}
for n in sys.argv[1:]:
    try: out[n] = m.version(n)
    except m.PackageNotFoundError: out[n] = None
print(json.dumps(out))
"""
_cache: dict[tuple, tuple[float, dict]] = {}          # kết quả hỏi phiên bản, nhớ 60 giây


def find_env_python(library: str, version: str) -> str | None:
    """Python của venv envs/<library>-<version>/ nếu mentor/quản trị đã tạo."""
    if not library or not version:
        return None
    names = {library, library.lower(), library.lower().replace("_", "-"), library.lower().replace("-", "_")}
    for name in sorted(names):
        for rel in ("bin/python", "Scripts/python.exe"):
            p = config.ENVS_DIR / f"{name}-{version}" / rel
            if p.is_file():
                return str(p)
    return None


def _installed(python: str, names: list[str]) -> dict:
    key = (python, tuple(names))
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < 60:
        return hit[1]
    try:
        r = subprocess.run([python, "-I", "-c", _SCRIPT, *names], capture_output=True, text=True, timeout=30)
        data = json.loads(r.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        data = {"_error": True}
    _cache[key] = (time.monotonic(), data)
    return data


def _matches(installed: str | None, required: str) -> bool:
    if not installed:
        return False
    required = required.strip().lstrip("v")
    return installed == required or installed.startswith(required + ".")


def python_for(library: str, version: str, packages: list[str] | None = None) -> dict:
    """Chọn Python để chạy bài. Trả về:
    {"python": đường_dẫn, "warnings": [...], "error": None | "lý do không chạy được"}"""
    python = find_env_python(library, version) or config.PYTHON
    pins: dict[str, str] = {}
    if library and version:
        pins[library] = version
    for spec in packages or []:
        m = _ONLY_EQ.match(str(spec))                    # chỉ kiểm tra loại ghim cứng name==x.y.z
        if m:
            pins[m.group(1)] = m.group(2)
    result = {"python": python, "warnings": [], "error": None}
    if not pins:
        return result
    info = _installed(python, list(pins))
    if info.get("_error"):
        result["error"] = f"Không chạy được Python của sandbox ({python}); kiểm tra SANDBOX_PYTHON."
        return result
    stdlib = set(info.get("_stdlib", []))
    problems = []
    for name, want in pins.items():
        if name.lower().replace("-", "_") in stdlib:     # thư viện chuẩn: không có "phiên bản" riêng
            continue
        have = info.get(name)
        if not _matches(have, want):
            problems.append(f"{name}: bài yêu cầu {want}, môi trường có " + (have if have else "(chưa cài)"))
    if problems:
        hint = (f" Tạo môi trường đúng phiên bản: python -m venv envs/{library}-{version} && "
                f"envs/{library}-{version}/bin/pip install {library}=={version} pytest")
        msg = "Môi trường sandbox không khớp phiên bản của bài: " + "; ".join(problems) + "." + hint
        if config.STRICT_VERSION:
            result["error"] = msg
        else:
            result["warnings"].append(msg)
    return result


# ---------------------------------------------------------------------------------------------
#  Tự dựng môi trường (app gọi POST /envs khi mentor tạo khóa): mentor KHÔNG phải cấu hình sandbox bằng tay
# ---------------------------------------------------------------------------------------------
_LIB_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,49}$")
_VER_OK = re.compile(r"^\d+(\.\d+){0,3}$")
_TOOLCHAIN = {"c++": ("g++",), "cpp": ("g++",), "java": ("javac",), "javascript": ("node",), "typescript": ("node",)}
_provision_lock = threading.Lock()                     # mỗi lần chỉ dựng một venv: pip song song dễ hỏng và tốn RAM


def _venv_python(d: Path) -> str | None:
    for rel in ("bin/python", "Scripts/python.exe"):
        if (d / rel).is_file():
            return str(d / rel)
    return None


def provision_env(library: str, version: str, language: str = "python") -> dict:
    """Bảo đảm có môi trường đúng phiên bản cho khóa học. Trả {"state": ready|failed|unavailable, "message": ...}.
    Python: tạo envs/<thư-viện>-<phiên-bản>/ và `pip install` CHỈ từ wheel dựng sẵn (--only-binary): không chạy setup.py lạ trên máy chủ.
    Ngôn ngữ biên dịch: chỉ kiểm tra image đã có trình biên dịch."""
    lang = (language or "python").strip().lower()
    if lang != "python":
        tools = _TOOLCHAIN.get(lang)
        if tools is None:
            return {"state": "unavailable", "message": f"Sandbox chưa hỗ trợ ngôn ngữ '{language}'."}
        missing = [t for t in tools if not shutil.which(t)]
        return ({"state": "failed", "message": f"Sandbox thiếu {', '.join(missing)}. Build lại image với WITH_CPP/WITH_JAVA/WITH_NODE=1."}
                if missing else {"state": "ready", "message": f"Sandbox đã có công cụ chạy {language}."})
    if not _LIB_OK.match(library or "") or not _VER_OK.match(version or ""):
        return {"state": "failed", "message": "Tên thư viện hoặc phiên bản không hợp lệ."}
    have = find_env_python(library, version)
    if have and _matches(_installed(have, [library]).get(library), version):
        return {"state": "ready", "message": f"Đã có môi trường {library} {version}."}
    if not config.ALLOW_PROVISION:
        return {"state": "unavailable", "message": "Sandbox không cho tự cài thư viện (SANDBOX_ALLOW_PROVISION=0). "
                                                   f"Nhờ quản trị viên build sandbox với SANDBOX_LIBS={library}=={version}."}
    target = config.ENVS_DIR / f"{library}-{version}"
    with _provision_lock:
        if (py := _venv_python(target)) and _matches(_installed(py, [library]).get(library), version):
            return {"state": "ready", "message": f"Đã có môi trường {library} {version}."}
        try:
            config.ENVS_DIR.mkdir(parents=True, exist_ok=True)
            shutil.rmtree(target, ignore_errors=True)                           # bản dựng dở lần trước
            subprocess.run([sys.executable, "-m", "venv", str(target)], check=True, capture_output=True, timeout=180)
            py = _venv_python(target)
            r = subprocess.run([py, "-m", "pip", "install", "--no-input", "--disable-pip-version-check", "--only-binary=:all:",
                                f"{library}=={version}", "pytest"], capture_output=True, text=True, timeout=900)
            if r.returncode != 0:
                raise RuntimeError((r.stderr or r.stdout)[-400:])
            _cache.clear()
            if not _matches(_installed(py, [library]).get(library), version):
                raise RuntimeError(f"Cài xong nhưng phiên bản không khớp {version}.")
        except (OSError, subprocess.SubprocessError, RuntimeError) as e:
            shutil.rmtree(target, ignore_errors=True)
            return {"state": "failed", "message": "Không tự cài được (thư viện cần biên dịch từ mã nguồn, hoặc không có mạng?). "
                                                  f"Nhờ quản trị viên build sandbox với SANDBOX_LIBS={library}=={version}. Chi tiết: {str(e)[-300:]}"}
    return {"state": "ready", "message": f"Đã dựng môi trường {library} {version}."}
