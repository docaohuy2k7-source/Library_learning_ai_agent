"""SANDBOX: chạy code trong môi trường tách biệt và trả về kết quả.

Các lớp bảo vệ khi chạy code người dùng:
  1. Thư mục tạm riêng cho mỗi lần chạy, chạy xong thì xoá sạch.
  2. Giới hạn thời gian, CPU, RAM và kích thước file ghi ra.
  3. Biến môi trường "sạch": code người dùng KHÔNG nhìn thấy GITHUB_TOKEN hay key nào.
  4. Chặn mạng (unshare -rn) nếu máy hỗ trợ.
  5. Chương trình giao diện chạy trên màn hình ảo Xvfb, sau đó chụp ảnh làm bằng chứng.
Khi chạy thật trên server, nên đặt toàn bộ project trong Docker
để tách thêm một lớp nữa.
"""
import os                                   # killpg, pipe: quản lý tiến trình và ống dẫn
import resource                             # setrlimit: đặt giới hạn tài nguyên (chỉ có trên Linux)
import select                               # select: chờ dữ liệu có timeout
import shutil                               # rmtree: xoá thư mục; which: tìm chương trình
import signal                               # SIGKILL...: tên các tín hiệu dừng tiến trình
import subprocess                           # Popen: chạy chương trình con
import tempfile                             # mkdtemp: tạo thư mục tạm
import time                                 # monotonic: đo thời gian chạy
import uuid                                 # uuid4: tạo tên file ảnh không trùng
from dataclasses import dataclass, asdict   # asdict: đổi dataclass thành dict để xuất JSON
from functools import lru_cache             # lru_cache: nhớ kết quả, chỉ kiểm tra 1 lần
from pathlib import Path

from . import config                        # cấu hình đọc từ .env
from .languages import get_language

FILE_LIMIT = 10 * 1024 * 1024               # mỗi file code người dùng ghi ra tối đa 10 MB


@dataclass
class RunResult:
    """Kết quả một lần chạy."""
    status: str                 # ok | compile_error | runtime_error | timeout | memory_limit
                                # output_limit | gui_opened | gui_no_window | gui_closed_early
                                # internal_error
    stdout: str = ""            # những gì chương trình in ra
    stderr: str = ""            # thông báo lỗi
    exit_code: int | None = None  # mã thoát (0 = bình thường, âm = bị tín hiệu giết)
    time: float = 0.0           # số giây đã chạy
    screenshot: str | None = None  # đường dẫn ảnh chụp (chỉ có với chương trình giao diện)

    def to_dict(self) -> dict:
        return asdict(self)


# ----------------------------------------------------------------- các hàm phụ
def _make_limits(cpu_seconds: float, memory_mb: int | None):
    """Tạo hàm đặt giới hạn. Hàm này chạy trong tiến trình con NGAY TRƯỚC khi chạy code."""
    def apply():
        cpu = int(cpu_seconds) + 1                                   # làm tròn lên
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))      # giới hạn giây CPU
        if memory_mb:                                                # None = không giới hạn RAM
            mem = memory_mb * 1024 * 1024                            # MB -> byte
            resource.setrlimit(resource.RLIMIT_AS, (mem, mem))       # giới hạn bộ nhớ ảo
        resource.setrlimit(resource.RLIMIT_FSIZE, (FILE_LIMIT, FILE_LIMIT))  # file tối đa 10MB
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))             # không tạo file core dump
    return apply


def _safe_env(home: Path, display: str | None = None) -> dict:
    """Biến môi trường tối thiểu: KHÔNG copy os.environ để không lộ key."""
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(home),                  # HOME trỏ vào thư mục tạm
        "LANG": "C.UTF-8",                  # cho phép in tiếng Việt
        "PYTHONIOENCODING": "utf-8",
        "OPENBLAS_NUM_THREADS": "1",        # numpy/pandas chạy 1 luồng, đỡ tốn RAM
        "OMP_NUM_THREADS": "1",
    }
    if display:
        env["DISPLAY"] = display            # chương trình giao diện vẽ lên màn hình ảo này
    return env


@lru_cache(maxsize=1)
def _network_prefix() -> tuple[str, ...]:
    """Trả về ("unshare", "-rn") nếu chặn mạng được, ngược lại trả về tuple rỗng."""
    if not config.BLOCK_NETWORK or not shutil.which("unshare"):
        return ()
    ok = subprocess.run(["unshare", "-rn", "true"], capture_output=True).returncode == 0
    return ("unshare", "-rn") if ok else ()   # thử 1 lần; máy không cho phép thì bỏ qua


def _kill_group(proc: subprocess.Popen) -> None:
    """Giết tiến trình và mọi tiến trình con của nó (cả nhóm)."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass                                 # đã chết rồi thì thôi
    proc.wait()


def _read(path: Path) -> str:
    """Đọc tối đa OUTPUT_LIMIT byte của file output."""
    with open(path, "rb") as f:
        data = f.read(config.OUTPUT_LIMIT + 1)
    text = data[: config.OUTPUT_LIMIT].decode("utf-8", errors="replace")
    if len(data) > config.OUTPUT_LIMIT:
        text += "\n...[output bị cắt bớt]"
    return text


def _execute(cmd, workdir, outdir, env, stdin, timeout, limits):
    """Chạy một lệnh (không có giao diện). Trả về (exit_code, stdout, stderr, giây, quá_giờ)."""
    out_path, err_path = outdir / "stdout.txt", outdir / "stderr.txt"
    # Ghi output ra file (nằm NGOÀI thư mục làm việc) để in vô hạn cũng không làm đầy RAM
    with open(out_path, "wb") as out, open(err_path, "wb") as err:
        start = time.monotonic()
        proc = subprocess.Popen(
            cmd, cwd=workdir, env=env,
            stdin=subprocess.PIPE, stdout=out, stderr=err,
            preexec_fn=limits,               # đặt giới hạn trước khi chạy
            start_new_session=True,          # nhóm tiến trình riêng, để giết được cả nhóm
        )
        timed_out = False
        try:
            proc.communicate(stdin.encode(), timeout=timeout)  # gửi input, chờ chạy xong
        except subprocess.TimeoutExpired:
            timed_out = True                 # chạy quá thời gian cho phép
        _kill_group(proc)                    # luôn dọn tiến trình con còn sót lại
        elapsed = time.monotonic() - start
    return proc.returncode, _read(out_path), _read(err_path), elapsed, timed_out


def _classify(code: int, stderr: str, timed_out: bool) -> str:
    """Từ mã thoát và stderr, suy ra trạng thái dễ hiểu."""
    if timed_out or code in (-signal.SIGXCPU, -signal.SIGKILL):
        return "timeout"                     # quá thời gian / hết giây CPU
    if code == -signal.SIGXFSZ or "File too large" in stderr:
        return "output_limit"                # in/ghi ra quá nhiều (C++ bị tín hiệu, Python báo lỗi)
    if any(k in stderr for k in ("MemoryError", "bad_alloc", "OutOfMemoryError")):
        return "memory_limit"                # Python / C++ / Java báo hết RAM
    return "ok" if code == 0 else "runtime_error"


# ------------------------------------------------------- màn hình ảo cho giao diện
def _start_xvfb() -> tuple[subprocess.Popen, str]:
    """Bật màn hình ảo Xvfb, trả về (tiến trình, tên màn hình vd ':5')."""
    r, w = os.pipe()                         # ống dẫn để Xvfb báo lại số màn hình nó chọn
    proc = subprocess.Popen(
        ["Xvfb", "-displayfd", str(w), "-screen", "0", config.SCREEN, "-nolisten", "tcp"],
        pass_fds=(w,), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    os.close(w)                              # tiến trình cha không ghi vào ống này
    try:
        ready, _, _ = select.select([r], [], [], 10)   # chờ tối đa 10 giây
        number = os.read(r, 32).decode().strip() if ready else ""
    finally:
        os.close(r)
    if not number:
        _kill_group(proc)
        raise RuntimeError("Không bật được màn hình ảo Xvfb")
    return proc, f":{number}"


def _screen_has_window(png: Path) -> bool:
    """Ảnh chụp có nội dung (không phải toàn một màu nền) => có cửa sổ được mở."""
    try:
        from PIL import Image                # Pillow là tuỳ chọn
    except ImportError:
        return True                          # không có Pillow thì không kiểm tra được, coi như có
    with Image.open(png) as img:
        return img.convert("RGB").getcolors(maxcolors=1) is None  # None = nhiều hơn 1 màu


def _run_gui(cmd, workdir, stdin, limits) -> RunResult:
    """Chạy chương trình giao diện: mở trên màn hình ảo, đợi, chụp ảnh, rồi tắt."""
    xvfb, display = _start_xvfb()
    try:
        start = time.monotonic()
        proc = subprocess.Popen(
            cmd, cwd=workdir, env=_safe_env(workdir, display),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            preexec_fn=limits, start_new_session=True,
        )
        try:
            # Nếu chương trình tự thoát trong GUI_WAIT giây => cửa sổ không trụ lại được
            out, err = proc.communicate(stdin.encode(), timeout=config.GUI_WAIT)
            elapsed = time.monotonic() - start
            code = proc.returncode
            status = "gui_closed_early" if code == 0 else _classify(code, err.decode(errors="replace"), False)
            return RunResult(status, out.decode(errors="replace")[: config.OUTPUT_LIMIT],
                             err.decode(errors="replace")[: config.OUTPUT_LIMIT], code, elapsed)
        except subprocess.TimeoutExpired:
            pass                             # vẫn đang chạy sau GUI_WAIT giây => tốt, đi chụp ảnh

        config.SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
        png = config.SCREENSHOT_DIR / f"{uuid.uuid4().hex}.png"
        subprocess.run(["import", "-window", "root", "-display", display, str(png)],
                       capture_output=True, timeout=15)   # ImageMagick chụp toàn màn hình ảo
        elapsed = time.monotonic() - start
        _kill_group(proc)                    # tắt chương trình
        out, err = proc.communicate()        # lấy phần output đã in
        if not png.exists():
            return RunResult("internal_error", stderr="Không chụp được màn hình", time=elapsed)
        status = "gui_opened" if _screen_has_window(png) else "gui_no_window"
        return RunResult(status, out.decode(errors="replace")[: config.OUTPUT_LIMIT],
                         err.decode(errors="replace")[: config.OUTPUT_LIMIT],
                         None, elapsed, str(png))
    finally:
        _kill_group(xvfb)                    # luôn tắt màn hình ảo


# ------------------------------------------------------------------ hàm chính
def run_code(code: str, language: str, stdin: str = "", gui: bool = False,
             build_flags: list[str] | None = None, python: str | None = None) -> RunResult:
    """Chạy `code` viết bằng `language` trong sandbox.

    stdin       : dữ liệu nhập cho chương trình
    gui         : True nếu là chương trình có cửa sổ (vd imgui, Swing)
    build_flags : cờ thêm khi biên dịch, vd ["-lglfw", "-lGL"] cho imgui
    python      : đường dẫn python của venv (từ ensure_env); None = SANDBOX_PYTHON. Chỉ dùng cho Python
    """
    try:
        lang = get_language(language)
    except ValueError as e:
        return RunResult("internal_error", stderr=str(e))

    base = Path(tempfile.mkdtemp(prefix="sandbox_"))   # thư mục tạm riêng cho lần chạy này
    workdir = base / "work"                            # code người dùng chỉ nằm ở đây
    workdir.mkdir()
    try:
        src = lang.source_name(code)                   # main.py / main.cpp / Main.java
        (workdir / src).write_text(code, encoding="utf-8")
        values = {"src": src, "exe": "main", "cls": Path(src).stem, "mem": config.MEMORY_MB,
                  "python": python or config.PYTHON}
        env = _safe_env(workdir)

        # ---- Bước 1: biên dịch (C++/Java) ----
        if lang.compile_cmd:
            cmd = [p.format(**values) for p in lang.compile_cmd] + list(build_flags or [])
            limits = _make_limits(config.COMPILE_TIME_LIMIT, None)   # trình biên dịch cần nhiều RAM
            code_, out, err, t, timed_out = _execute(cmd, workdir, base, env, "",
                                                     config.COMPILE_TIME_LIMIT, limits)
            if timed_out or code_ != 0:
                return RunResult("compile_error", out, err or "Biên dịch quá thời gian", code_, t)

        # ---- Bước 2: chạy ----
        cmd = list(_network_prefix()) + [p.format(**values) for p in lang.run_cmd]
        mem = config.MEMORY_MB if lang.limit_memory else None
        if gui:
            limits = _make_limits(config.GUI_WAIT + config.TIME_LIMIT, mem)
            return _run_gui(cmd, workdir, stdin, limits)
        limits = _make_limits(config.TIME_LIMIT, mem)
        code_, out, err, t, timed_out = _execute(cmd, workdir, base, env, stdin,
                                                 config.TIME_LIMIT, limits)
        if code_ is not None and code_ < 0 and not err.strip():
            # bị hệ điều hành giết mà không in lỗi gì (vd segfault C++): ghi tên tín hiệu cho dễ hiểu
            err = f"Chương trình bị dừng bởi tín hiệu {signal.Signals(-code_).name}"
        return RunResult(_classify(code_, err, timed_out), out, err, code_, t)
    except Exception as e:                             # lỗi của chính sandbox, không phải của người dùng
        return RunResult("internal_error", stderr=f"{type(e).__name__}: {e}")
    finally:
        shutil.rmtree(base, ignore_errors=True)        # luôn xoá thư mục tạm
