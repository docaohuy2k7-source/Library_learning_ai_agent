"""Đọc cấu hình từ file .env (phần ENVIRONMENT).

Mọi con số giới hạn của sandbox đều lấy ở đây, để đổi cấu hình
chỉ cần sửa .env, không phải sửa code.
"""
import os                                   # os.getenv: đọc biến môi trường
import sys                                  # sys.executable: python đang chạy chương trình này
from pathlib import Path                    # Path: xử lý đường dẫn file gọn gàng
from dotenv import load_dotenv              # load_dotenv: nạp file .env vào biến môi trường

# Thư mục gốc của project = thư mục cha của thư mục "sandbox/"
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Nạp file .env ở thư mục gốc. Nếu không có file thì bỏ qua (dùng giá trị mặc định).
load_dotenv(PROJECT_ROOT / ".env")


def _float(name: str, default: float) -> float:
    """Đọc một biến môi trường kiểu số thực; thiếu thì trả về default."""
    return float(os.getenv(name) or default)


def _int(name: str, default: int) -> int:
    """Đọc một biến môi trường kiểu số nguyên; thiếu thì trả về default."""
    return int(os.getenv(name) or default)


# ---- Các giới hạn của sandbox ----
TIME_LIMIT = _float("SANDBOX_TIME_LIMIT", 5)                 # giây chạy tối đa
COMPILE_TIME_LIMIT = _float("SANDBOX_COMPILE_TIME_LIMIT", 60)  # giây biên dịch tối đa
MEMORY_MB = _int("SANDBOX_MEMORY_MB", 512)                   # RAM tối đa (MB)
OUTPUT_LIMIT = _int("SANDBOX_OUTPUT_LIMIT", 65536)           # byte output giữ lại
GUI_WAIT = _float("SANDBOX_GUI_WAIT", 3)                     # giây chờ trước khi chụp màn hình
SCREEN = os.getenv("SANDBOX_SCREEN") or "1280x720x24"        # rộng x cao x độ sâu màu
BLOCK_NETWORK = (os.getenv("SANDBOX_BLOCK_NETWORK") or "1") == "1"  # True = chặn mạng

# Thư mục lưu ảnh chụp; đường dẫn tương đối thì tính từ thư mục gốc project
SCREENSHOT_DIR = PROJECT_ROOT / (os.getenv("SANDBOX_SCREENSHOT_DIR") or "screenshots")

# Python dùng để chạy code người dùng. Nên trỏ tới một venv riêng đã cài ĐÚNG phiên bản
# thư viện mà planner nghiên cứu (vd pandas==2.2.2). Để trống = dùng python đang chạy sandbox.
PYTHON = os.getenv("SANDBOX_PYTHON") or sys.executable

# ---- Môi trường theo từng thư viện (envmanager.py) ----
# Thư mục chứa các venv đã tạo (mỗi thư viện + phiên bản một venv)
ENV_DIR = PROJECT_ROOT / (os.getenv("SANDBOX_ENV_DIR") or "envs")
# 1 = verify_plan tự tạo venv đúng phiên bản theo plan; 0 = dùng SANDBOX_PYTHON như cũ
AUTO_ENV = (os.getenv("SANDBOX_AUTO_ENV") or "1") == "1"
# Phiên bản Python ưu tiên khi plan không ghi (vd 3.12). Trống = bản đang chạy sandbox
DEFAULT_PYTHON = os.getenv("SANDBOX_DEFAULT_PYTHON") or ""
# 1 = cho cài gói chỉ có mã nguồn (pip sẽ chạy setup.py của gói đó, kém an toàn)
ALLOW_SDIST = (os.getenv("SANDBOX_ALLOW_SDIST") or "0") == "1"
# Thời gian tối đa (giây) để tạo venv + cài gói
ENV_TIMEOUT = _float("SANDBOX_ENV_TIMEOUT", 600)
# auto = dùng uv nếu máy có (nhanh hơn nhiều); 0 = luôn dùng venv + pip
USE_UV = os.getenv("SANDBOX_USE_UV") or "auto"

# Số bài kiểm tra chạy song song khi kiểm tra cả file plan
WORKERS = _int("SANDBOX_WORKERS", 4)

# ---- Key của nhóm (sandbox KHÔNG đưa key này cho code người dùng) ----
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
