"""Đọc cấu hình từ file .env (phần ENVIRONMENT).

Mọi con số giới hạn của sandbox đều lấy ở đây, để đổi cấu hình
chỉ cần sửa .env, không phải sửa code.
"""
import os                                   # os.getenv: đọc biến môi trường
import sys                                  # sys.executable: python đang chạy chương trình này
import tempfile                             # gettempdir: thư mục tạm của hệ thống
from pathlib import Path                    # Path: xử lý đường dẫn file gọn gàng

try:
    from dotenv import load_dotenv          # load_dotenv: nạp file .env vào biến môi trường
except ImportError:                         # chưa cài python-dotenv: dùng bộ đọc .env đơn giản bên dưới
    def load_dotenv(path):
        """Đọc file .env dạng KEY=VALUE (bỏ dòng trống/chú thích, bỏ ngoặc kép). Không ghi đè biến đã có."""
        try:
            lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
        except OSError:
            return False
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key, value = key.strip().removeprefix("export ").strip(), value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            elif " #" in value:
                value = value.split(" #", 1)[0].rstrip()
            os.environ.setdefault(key, value)
        return True

# Thư mục gốc của project = thư mục cha của thư mục "sandbox/"
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Nạp file .env ở thư mục gốc. Nếu không có file thì bỏ qua (dùng giá trị mặc định).
load_dotenv(PROJECT_ROOT / ".env")


def _num(name: str, default, cast):
    """Đọc biến môi trường kiểu số; thiếu thì dùng default, sai định dạng thì báo rõ tên biến."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return cast(raw)
    except ValueError:
        raise ValueError(f"Biến {name} trong .env phải là số, nhưng đang là {raw!r}") from None


def _float(name: str, default: float) -> float:
    return _num(name, default, float)


def _int(name: str, default: int) -> int:
    return _num(name, default, int)


def _path(name: str, default: Path) -> Path:
    """Đường dẫn tương đối trong .env luôn tính từ thư mục gốc project (KHÔNG tính từ thư mục
    đang đứng và cũng không tính từ thư mục tạm nơi code người dùng chạy)."""
    p = Path(os.getenv(name) or default).expanduser()
    return p if p.is_absolute() else PROJECT_ROOT / p


# ---- Các giới hạn của sandbox ----
TIME_LIMIT = _float("SANDBOX_TIME_LIMIT", 5)                 # giây chạy tối đa cho 1 chương trình
COMPILE_TIME_LIMIT = _float("SANDBOX_COMPILE_TIME_LIMIT", 60)  # giây biên dịch tối đa
MEMORY_MB = _int("SANDBOX_MEMORY_MB", 512)                   # RAM tối đa (MB)
OUTPUT_LIMIT = _int("SANDBOX_OUTPUT_LIMIT", 65536)           # byte output giữ lại
GUI_WAIT = _float("SANDBOX_GUI_WAIT", 3)                     # giây chờ trước khi chụp màn hình
SCREEN = os.getenv("SANDBOX_SCREEN") or "1280x720x24"        # rộng x cao x độ sâu màu
BLOCK_NETWORK = (os.getenv("SANDBOX_BLOCK_NETWORK") or "1") == "1"  # True = chặn mạng

# 1 = máy KHÔNG cách ly được (unshare bị cấm) thì từ chối chạy code, thay vì chạy trần.
REQUIRE_ISOLATION = (os.getenv("SANDBOX_REQUIRE_ISOLATION") or "0") == "1"

# Thư mục lưu ảnh chụp; đường dẫn tương đối thì tính từ thư mục gốc project
SCREENSHOT_DIR = _path("SANDBOX_SCREENSHOT_DIR", Path("screenshots"))

# Python dùng để chạy code người dùng. Nên trỏ tới một venv riêng đã cài ĐÚNG phiên bản
# thư viện mà planner nghiên cứu (vd pandas==2.2.2). Để trống = dùng python đang chạy sandbox.
# Đường dẫn tương đối (vd envs/pandas-2.2.2/bin/python) được tính từ thư mục gốc project.
PYTHON = str(_path("SANDBOX_PYTHON", Path(sys.executable))) if os.getenv("SANDBOX_PYTHON") else sys.executable

# Số bài kiểm tra chạy song song khi kiểm tra cả file plan / số request /run xử lý cùng lúc
WORKERS = _int("SANDBOX_WORKERS", 4)

# ---- Máy chủ HTTP (POST /run) ----
HOST = os.getenv("SANDBOX_HOST") or "127.0.0.1"              # mặc định chỉ nhận kết nối từ chính máy này
PORT = _int("SANDBOX_PORT", 8000)
MAX_BODY_BYTES = _int("SANDBOX_MAX_BODY", 2 * 1024 * 1024)   # request lớn hơn thì bị từ chối (413)
PYTEST_TIME_LIMIT = _float("SANDBOX_PYTEST_TIME_LIMIT", 20)  # giây tối đa cho cả phiên pytest của 1 bài nộp
MAX_CODE_CHARS = _int("SANDBOX_MAX_CODE_CHARS", 200_000)     # độ dài code người học tối đa
MAX_TOTAL_SECONDS = _float("SANDBOX_MAX_TOTAL_SECONDS", 50)  # trần tổng thời gian 1 request (client chờ 60s)
LOG_DIR = _path("SANDBOX_LOG_DIR", Path("logs"))             # nơi lưu bằng chứng mỗi lần chạy (log_id)
ENVS_DIR = _path("SANDBOX_ENVS_DIR", Path("envs"))           # venv theo từng thư viện: envs/<lib>-<version>/
# 1 = phiên bản thư viện trong môi trường khác plan thì KHÔNG chạy (tránh chấm sai); 0 = chạy nhưng cảnh báo
STRICT_VERSION = (os.getenv("SANDBOX_STRICT_VERSION") or "1") == "1"
ALLOW_PROVISION = (os.getenv("SANDBOX_ALLOW_PROVISION") or "1") == "1"       # cho phép app nhờ sandbox tự dựng venv đúng phiên bản (POST /envs)

# Mỗi lần chạy có một thư mục tạm riêng nằm trong RUN_DIR
# (tên có kèm user id để hai user trên cùng máy không giẫm lên thư mục của nhau)
_uid = os.getuid() if hasattr(os, "getuid") else os.getenv("USERNAME", "user")
RUN_DIR = Path(os.getenv("SANDBOX_RUN_DIR") or Path(tempfile.gettempdir()) / f"sandbox-runs-{_uid}")

# ---- Key của nhóm (sandbox KHÔNG đưa key này cho code người dùng) ----
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
