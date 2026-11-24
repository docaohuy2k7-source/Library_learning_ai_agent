"""QUẢN LÝ MÔI TRƯỜNG: mỗi thư viện + phiên bản có một venv riêng.

Vì sao cần: plan của planner nói "pandas 2.2.2", bài khác nói "numpy 1.26", mỗi cái cần
đúng phiên bản và có thể cần cả phiên bản Python khác nhau. Module này tự tạo venv
cho từng plan, cài đúng thư viện vào đó, rồi cache lại để lần sau dùng ngay.

Luồng chính:
    spec = EnvSpec.from_plan(plan)      # đọc library / version / environment từ plan
    info = ensure_env(spec)             # tạo venv nếu chưa có (có thì dùng lại)
    info["python"]                      # đường dẫn python của venv, đưa cho run_code(python=...)

Trường tuỳ chọn trong plan JSON (planner không bắt buộc phải thêm):
    "environment": {
        "pip_name": "scikit-learn",          # tên cài đặt, nếu khác "library" (vd Pillow, opencv-python)
        "python": "3.12",                    # ép phiên bản Python; bỏ trống = tự chọn bản cài được
        "extra_packages": ["numpy<2.1"],     # thư viện phụ cần cài cùng
        "install": false                     # false = KHÔNG tạo môi trường (vd plan demo, thư viện hệ thống)
    }

Bảo mật: plan do AI sinh ra nên mọi tên gói / phiên bản đều được kiểm tra định dạng trước
khi đưa cho pip (chặn kiểu "--index-url=..."), và mặc định chỉ cài gói có sẵn bản wheel
(SANDBOX_ALLOW_SDIST=0) để pip không chạy setup.py của gói lạ.
"""
import fcntl                                  # khoá file: 2 tiến trình không cùng tạo 1 venv
import hashlib                                # băm danh sách gói phụ để đặt tên thư mục
import json
import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import config

# Các mẫu hợp lệ. Gói / phiên bản không khớp thì từ chối ngay, không đưa cho pip.
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.!+_-]*$")
PYVER_RE = re.compile(r"^3\.\d{1,2}$")
_OP = r"(?:==|>=|<=|~=|!=|<|>)[A-Za-z0-9.*+!_-]+"
REQ_RE = re.compile(rf"^[A-Za-z0-9][A-Za-z0-9._-]*(?:\[[A-Za-z0-9,._-]+\])?(?:{_OP}(?:,{_OP})*)?$")

# Thứ tự thử khi plan không ép phiên bản Python: bản đang chạy sandbox trước,
# rồi các bản có nhiều wheel nhất.
FALLBACK_PYTHONS = ("3.12", "3.11", "3.10", "3.13")


class EnvError(Exception):
    """Lỗi khi tạo môi trường (thông báo đã viết sẵn bằng tiếng Việt)."""


# ------------------------------------------------------------------ mô tả môi trường
@dataclass(frozen=True)
class EnvSpec:
    library: str                      # tên cài bằng pip, vd "pandas"
    version: str | None = None        # "2.2.2"; None = bản mới nhất
    python: str | None = None         # "3.12"; None = tự chọn
    extra: tuple[str, ...] = ()       # gói phụ, vd ("numpy<2.1",)

    def __post_init__(self):
        if not NAME_RE.match(self.library or ""):
            raise EnvError(f"Tên thư viện không hợp lệ: {self.library!r}")
        if self.version is not None and not VERSION_RE.match(self.version):
            raise EnvError(f"Phiên bản không hợp lệ: {self.version!r}")
        if self.python is not None and not PYVER_RE.match(self.python):
            raise EnvError(f"Phiên bản Python không hợp lệ: {self.python!r} (ví dụ đúng: 3.12)")
        for req in self.extra:
            if not REQ_RE.match(req):
                raise EnvError(f"Gói phụ không hợp lệ: {req!r}")

    @classmethod
    def create(cls, library: str, version: str | None = None, python: str | None = None,
               extra=()) -> "EnvSpec":
        """Tạo spec từ dữ liệu thô: bỏ chữ 'v' đầu phiên bản, bỏ khoảng trắng trong gói phụ."""
        version = (str(version).strip().lstrip("vV") or None) if version else None
        extra = tuple(re.sub(r"\s+", "", str(e)) for e in (extra or ()))
        return cls(str(library).strip(), version, python, extra)

    @classmethod
    def from_plan(cls, plan: dict) -> "EnvSpec | None":
        """Đọc spec từ plan. Trả về None nếu plan không cần / không cho tạo môi trường."""
        env = plan.get("environment") or {}
        if env.get("install") is False:
            return None
        library = env.get("pip_name") or plan.get("library")
        if not library:
            return None
        return cls.create(library, env.get("version") or plan.get("version"),
                          env.get("python"), env.get("extra_packages") or ())

    @property
    def requirements(self) -> list[str]:
        """Danh sách yêu cầu đưa cho pip."""
        main = f"{self.library}=={self.version}" if self.version else self.library
        return [main, *self.extra]

    @property
    def dir_name(self) -> str:
        """Tên thư mục venv, đọc được bằng mắt: pandas-2.2.2, pandas-2.2.2-py3.12, ...-a1b2c3."""
        name = f"{self.library.lower()}-{self.version or 'latest'}"
        if self.python:
            name += f"-py{self.python}"
        if self.extra:
            name += "-" + hashlib.sha1("|".join(sorted(self.extra)).encode()).hexdigest()[:6]
        return name


# ---------------------------------------------------------------------- tiện ích
def same_version(a: str | None, b: str | None) -> bool:
    """So phiên bản kiểu pip: '2.2' == '2.2.0'."""
    def norm(v):
        parts = (v or "").strip().lstrip("vV").split(".")
        while len(parts) > 1 and parts[-1] == "0":
            parts.pop()
        return parts
    return bool(a) and bool(b) and norm(a) == norm(b)


def env_python(env_path: Path) -> Path:
    return env_path / "bin" / "python"


def _clean_env() -> dict:
    """Biến môi trường khi cài gói: giữ cấu hình mạng/proxy nhưng bỏ key bí mật của nhóm."""
    env = dict(os.environ)
    env.pop("GITHUB_TOKEN", None)
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    return env


def _run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=_clean_env())


def _tail(text: str, n: int = 500) -> str:
    """Phần cuối của thông báo lỗi, bỏ các dòng cảnh báo vô hại của uv/pip."""
    lines = [l for l in (text or "").splitlines() if l.strip() and not l.startswith("warning:")]
    return "\n".join(lines).strip()[-n:]


def _use_uv() -> bool:
    return config.USE_UV != "0" and shutil.which("uv") is not None


def _find_python(version: str) -> str | None:
    """Tìm file python phiên bản `version` (chỉ dùng khi không có uv)."""
    if version == f"{sys.version_info.major}.{sys.version_info.minor}":
        return sys.executable
    return shutil.which(f"python{version}")


@contextmanager
def _lock(path: Path):
    """Khoá theo từng môi trường: nhiều bài cùng cần 1 venv thì chỉ một bên tạo, bên kia chờ."""
    with open(path, "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


_LIST_SCRIPT = ("import importlib.metadata as m, json, sys;"
                "print(json.dumps({d.metadata['Name']: d.version for d in m.distributions()}))")


def _installed_packages(python: Path) -> dict:
    """Danh sách {gói: phiên bản} đang cài trong venv."""
    try:
        r = _run([str(python), "-I", "-c", _LIST_SCRIPT], 60)
        return json.loads(r.stdout) if r.returncode == 0 else {}
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return {}


def _lookup(packages: dict, name: str) -> str | None:
    """Tìm phiên bản của gói, bỏ qua khác biệt hoa/thường và '-' '_' '.'."""
    key = re.sub(r"[-_.]+", "-", name).lower()
    for pkg, ver in packages.items():
        if re.sub(r"[-_.]+", "-", pkg).lower() == key:
            return ver
    return None


# ------------------------------------------------------------------ tạo môi trường
def _create_venv(path: Path, pyver: str | None) -> None:
    """Tạo venv rỗng với đúng phiên bản Python (nếu pyver=None dùng python hiện tại)."""
    timeout = config.ENV_TIMEOUT
    if _use_uv():
        cmd = ["uv", "venv", "--python", pyver or f"{sys.version_info.major}.{sys.version_info.minor}",
               str(path)]
    else:
        py = _find_python(pyver) if pyver else sys.executable
        if not py:
            raise EnvError(f"Máy chưa cài Python {pyver}")
        cmd = [py, "-m", "venv", str(path)]
    r = _run(cmd, timeout)
    if r.returncode != 0:
        raise EnvError(f"Không tạo được venv Python {pyver or 'hiện tại'}: {_tail(r.stderr)}")


def _install(path: Path, requirements: list[str]) -> None:
    """Cài gói vào venv (mặc định chỉ nhận gói có wheel, không chạy setup.py)."""
    py = env_python(path)
    if _use_uv():
        cmd = ["uv", "pip", "install", "--python", str(py)]
        if not config.ALLOW_SDIST:
            cmd += ["--only-binary", ":all:"]
    else:
        cmd = [str(py), "-m", "pip", "install", "--disable-pip-version-check"]
        if not config.ALLOW_SDIST:
            cmd += ["--only-binary=:all:"]
    r = _run(cmd + requirements, config.ENV_TIMEOUT)
    if r.returncode != 0:
        raise EnvError(f"pip không cài được {' '.join(requirements)}: {_tail(r.stderr)}")


def _build(spec: EnvSpec, path: Path) -> dict:
    """Tạo venv từ đầu, thử lần lượt các phiên bản Python cho tới khi cài được."""
    current = f"{sys.version_info.major}.{sys.version_info.minor}"
    if spec.python:
        candidates = [spec.python]
    else:
        candidates = list(dict.fromkeys([config.DEFAULT_PYTHON or current, current, *FALLBACK_PYTHONS]))
    errors = []
    for pyver in candidates:
        try:
            if path.exists():
                shutil.rmtree(path)
            _create_venv(path, pyver)
            _install(path, spec.requirements)
        except (EnvError, OSError, subprocess.TimeoutExpired) as e:
            msg = str(e) if isinstance(e, EnvError) else f"{type(e).__name__}: {e}"
            errors.append(f"[Python {pyver}] {msg}")
            shutil.rmtree(path, ignore_errors=True)
            if "not found in the package registry" in msg:   # tên gói không tồn tại: đổi Python cũng vô ích
                break
            continue
        packages = _installed_packages(env_python(path))
        installed = _lookup(packages, spec.library)
        if installed is None:                        # cài xong mà không thấy => coi như thất bại
            errors.append(f"[Python {pyver}] cài xong nhưng không tìm thấy {spec.library}")
            shutil.rmtree(path, ignore_errors=True)
            continue
        r = _run([str(env_python(path)), "-c", "import sys;print('%d.%d'%sys.version_info[:2])"], 30)
        meta = {
            "name": spec.dir_name, "library": spec.library, "version": spec.version,
            "installed": installed, "python_version": r.stdout.strip() or pyver,
            "requirements": spec.requirements, "packages": packages,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        (path / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                                        encoding="utf-8")        # ghi cuối cùng = dấu "đã xong"
        return {"ok": True, "created": True, **meta, "python": str(env_python(path)), "path": str(path)}
    return {"ok": False, "created": False, "library": spec.library, "version": spec.version,
            "error": "Không tạo được môi trường:\n" + "\n".join(errors), "path": str(path)}


def ensure_env(spec: EnvSpec, *, force: bool = False) -> dict:
    """Trả về môi trường của `spec`, tạo mới nếu chưa có.

    Kết quả: {"ok": True/False, "python": đường dẫn python, "path": thư mục venv,
              "installed": phiên bản thực cài, "python_version": "3.12", "created": vừa tạo?,
              "error": lý do nếu ok=False, ...}
    Gọi lại với cùng spec sẽ dùng lại venv đã có (nhanh), trừ khi force=True.
    """
    config.ENV_DIR.mkdir(parents=True, exist_ok=True)
    path = config.ENV_DIR / spec.dir_name
    with _lock(config.ENV_DIR / f".{spec.dir_name}.lock"):
        meta_file = path / "meta.json"
        if meta_file.exists() and env_python(path).exists() and not force:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            return {"ok": True, "created": False, **meta,
                    "python": str(env_python(path)), "path": str(path)}
        return _build(spec, path)


def list_envs() -> list[dict]:
    """Liệt kê các môi trường đã tạo."""
    out = []
    for meta_file in sorted(config.ENV_DIR.glob("*/meta.json")):
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        meta.pop("packages", None)               # danh sách gói dài, không in khi liệt kê
        out.append({**meta, "path": str(meta_file.parent)})
    return out


def remove_env(name: str) -> bool:
    """Xoá môi trường theo tên thư mục (vd 'pandas-2.2.2'). Trả về True nếu có xoá."""
    if not NAME_RE.match(name):                  # chặn '../' đi ra ngoài thư mục envs
        raise EnvError(f"Tên môi trường không hợp lệ: {name!r}")
    path = config.ENV_DIR / name
    if not (path / "meta.json").exists():
        return False
    shutil.rmtree(path)
    return True
