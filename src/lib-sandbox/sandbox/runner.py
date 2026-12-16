"""SANDBOX: chạy code trong môi trường tách biệt và trả về kết quả.

Các lớp bảo vệ khi chạy code người dùng:
  1. Thư mục tạm riêng cho mỗi lần chạy, chạy xong thì xoá sạch.
  2. Giới hạn thời gian, CPU, RAM và kích thước file ghi ra.
  3. Biến môi trường "sạch": code người dùng KHÔNG nhìn thấy GITHUB_TOKEN hay key nào.
  4. Cách ly bằng namespace (unshare): chặn mạng, tiến trình riêng (không thấy / không giết được
     tiến trình của máy chủ; thoát là mọi tiến trình con chết theo), /tmp riêng (không để lại gì cho
     lần chạy sau, không thấy thư mục của lượt chạy khác), che file .env và thư mục khoá (~/.ssh...).
  5. Chương trình giao diện chạy trên màn hình ảo Xvfb, sau đó chụp ảnh làm bằng chứng.
Khi chạy thật trên server, nên đặt toàn bộ project trong Docker
để tách thêm một lớp nữa (và có hạn mức dung lượng đĩa).
"""
import os                                   # killpg, pipe: quản lý tiến trình và ống dẫn
import shlex                                 # quote: ghép lệnh shell an toàn
import sys                                   # stderr: ghi cảnh báo một lần
import select                               # select: chờ dữ liệu có timeout
import shutil                               # rmtree: xoá thư mục; which: tìm chương trình
import signal                               # SIGKILL...: tên các tín hiệu dừng tiến trình
import subprocess                           # Popen: chạy chương trình con
import tempfile                             # mkdtemp: tạo thư mục tạm
import time                                 # monotonic: đo thời gian chạy
import uuid                                 # uuid4: tạo tên file ảnh không trùng
from contextlib import contextmanager       # contextmanager: thư mục tạm tự dọn
from dataclasses import dataclass, asdict   # asdict: đổi dataclass thành dict để xuất JSON
from functools import lru_cache             # lru_cache: nhớ kết quả, chỉ kiểm tra 1 lần
from pathlib import Path, PurePosixPath

from . import config                        # cấu hình đọc từ .env
from .languages import get_language

try:
    import resource                         # setrlimit: giới hạn CPU/RAM (chỉ có trên Linux/macOS)
except ImportError:                         # Windows
    resource = None

IS_POSIX = os.name == "posix"               # False trên Windows: không có unshare, killpg, setrlimit
# Tên tín hiệu chỉ có trên Linux/macOS; trên Windows để None (không khớp mã thoát nào)
_SIGXCPU = getattr(signal, "SIGXCPU", None)
_SIGKILL = getattr(signal, "SIGKILL", None)
_SIGXFSZ = getattr(signal, "SIGXFSZ", None)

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
    if resource is None:                     # Windows: không đặt được; chỉ còn giới hạn thời gian (timeout)
        return None

    def apply():
        cpu = int(cpu_seconds) + 1                                   # làm tròn lên
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))      # giới hạn giây CPU
        if memory_mb:                                                # None = không giới hạn RAM
            mem = memory_mb * 1024 * 1024                            # MB -> byte
            resource.setrlimit(resource.RLIMIT_AS, (mem, mem))       # giới hạn bộ nhớ ảo
        resource.setrlimit(resource.RLIMIT_FSIZE, (FILE_LIMIT, FILE_LIMIT))  # file tối đa 10MB
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))             # không tạo file core dump
    return apply


def _safe_env(home: Path, display: str | None = None, extra: dict | None = None) -> dict:
    """Biến môi trường tối thiểu: KHÔNG copy os.environ để không lộ key."""
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(home),                  # HOME trỏ vào thư mục tạm
        "LANG": "C.UTF-8",                  # cho phép in tiếng Việt
        "PYTHONIOENCODING": "utf-8",
        "OPENBLAS_NUM_THREADS": "1",        # numpy/pandas chạy 1 luồng, đỡ tốn RAM
        "OMP_NUM_THREADS": "1",
    }
    if not IS_POSIX:                        # Windows cần PATH thật (tìm g++/node/java, DLL) và SystemRoot
        env["PATH"] = os.environ.get("PATH", "")
        env["SystemRoot"] = os.environ.get("SystemRoot", r"C:\Windows")
        env.update(USERPROFILE=str(home), TEMP=str(home), TMP=str(home), PYTHONUTF8="1")
    if display:
        env["DISPLAY"] = display            # chương trình giao diện vẽ lên màn hình ảo này
    env.update(extra or {})
    return env


# ------------------------------------------------------------------ cách ly (namespace)
# -r: tự làm "root" trong namespace riêng (không cần quyền root thật)   -n: không có mạng
# -m: bảng mount riêng   -p -f --mount-proc: tiến trình riêng, PID 1 chết thì cả cây tiến trình chết
_NS_FLAGS = ["-r", "-m", "-p", "-f", "--kill-child", "--mount-proc"]
_SECRET_DIRS = [".ssh", ".aws", ".gnupg", ".kube", ".docker", ".config/gcloud", ".config/gh"]
_SECRET_FILES = [".netrc", ".git-credentials", ".pgpass"]


def _under(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def _ns_flags() -> list[str]:
    return _NS_FLAGS + (["-n"] if config.BLOCK_NETWORK else [])


@lru_cache(maxsize=1)
def _isolation() -> tuple[str, str]:
    """Thử 1 lần xem máy cách ly được đến mức nào. Trả về (mức, ghi_chú):
    "full" = pid + mount + mạng | "net" = chỉ chặn mạng | "none" = không cách ly được."""
    if not IS_POSIX:
        return "none", ("Windows không có namespace: chỉ giới hạn được thời gian chạy (không giới hạn RAM, "
                        "không chặn mạng/đọc file). Hãy chạy sandbox trong WSL hoặc Docker khi chấm bài thật")
    if not shutil.which("unshare"):
        return "none", "không có lệnh `unshare` (cài util-linux)"
    try:
        # chạy đúng đoạn script thật trên một thư mục thử; phải thấy lại file đã tạo bên trong
        config.RUN_DIR.mkdir(parents=True, exist_ok=True)
        base = Path(tempfile.mkdtemp(prefix="probe_", dir=config.RUN_DIR))
        try:
            (base / "work").mkdir()
            (base / "work" / "ping").write_text("pong")
            cmd = ["unshare", *_ns_flags(), "sh", "-c", _script(base, base / "work"), "sh", "cat", "ping"]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=20, cwd=base / "work")
            if r.returncode == 0 and r.stdout == "pong":
                return "full", ""
        finally:
            shutil.rmtree(base, ignore_errors=True)
        if subprocess.run(["unshare", "-rn", "true"], capture_output=True, timeout=20).returncode == 0:
            return "net", "máy không cho tạo mount/pid namespace (vd Docker không có quyền): chỉ chặn được mạng"
        return "none", "máy không cho tạo namespace (unshare bị cấm)"
    except (OSError, subprocess.SubprocessError) as e:
        return "none", f"không thử được unshare: {e}"


def isolation_status() -> dict:
    """Cho /health và log: mức cách ly đang dùng."""
    level, note = _isolation()
    return {"level": level, "note": note, "network_blocked": config.BLOCK_NETWORK and level != "none",
            "required": config.REQUIRE_ISOLATION}


def _secret_paths() -> tuple[list[str], list[str]]:
    """File/thư mục chứa bí mật cần che khỏi code người dùng (chỉ những cái đang tồn tại)."""
    files: set[Path] = set()
    for d in [config.PROJECT_ROOT, *list(config.PROJECT_ROOT.parents)[:6]]:   # .env của sandbox và của cả project cha
        try:
            files.update(p for p in d.glob(".env*") if p.is_file())
        except OSError:
            pass
    dirs: list[Path] = []
    home = Path(os.path.expanduser("~"))
    for rel in _SECRET_DIRS:
        if (home / rel).is_dir():
            dirs.append(home / rel)
    files.update(home / rel for rel in _SECRET_FILES if (home / rel).is_file())
    return [str(f) for f in sorted(files)], [str(d) for d in dirs]


def _hide_dir(base: Path) -> Path:
    """Thư mục sẽ được "xoá trắng" (tmpfs) trong namespace để lượt chạy khác không thấy nhau.
    Ưu tiên cả /tmp (để cả những file code ghi vào /tmp cũng biến mất sau lần chạy), trừ khi
    python/project của sandbox nằm trong /tmp thì chỉ che thư mục RUN_DIR."""
    tmp = Path(tempfile.gettempdir())
    needed = [Path(config.PYTHON), config.PROJECT_ROOT, config.ENVS_DIR, config.LOG_DIR, config.SCREENSHOT_DIR]
    if _under(base, tmp) and not any(_under(p, tmp) for p in needed):
        return tmp
    return base.parent


def _script(base: Path, workdir: Path) -> str:
    """Đoạn shell chạy TRONG namespace, trước khi chạy code người dùng: che bí mật, dựng /tmp riêng."""
    masks_f, masks_d = _secret_paths()
    q = shlex.quote
    hide = _hide_dir(base)
    # Chỗ "cất tạm" thư mục của lượt chạy này (phải nằm NGOÀI vùng bị xoá trắng): /mnt, /media hoặc /srv
    stash = next((d for d in ("/mnt", "/media", "/srv") if Path(d).is_dir() and not _under(Path(d), hide)), None)
    if not stash:
        return "exit 97"
    return "; ".join([
        "mount --make-rprivate / || exit 97",
        *[f"mount --bind /dev/null {q(f)} 2>/dev/null" for f in masks_f],            # .env => file rỗng
        *[f"mount -t tmpfs -o size=1m tmpfs {q(d)} 2>/dev/null" for d in masks_d],   # ~/.ssh... => rỗng
        *[f"[ -d {d} ] && mount -t tmpfs -o size=64m tmpfs {d} 2>/dev/null" for d in ("/var/tmp", "/dev/shm")],
        # Cất thư mục lượt chạy này -> xoá trắng thư mục tạm -> gắn thư mục đó trở lại đúng chỗ cũ
        f"mount -t tmpfs -o size=1m tmpfs {stash} || exit 97",
        f"mkdir {stash}/b && mount --bind {q(str(base))} {stash}/b || exit 97",
        f"mount -t tmpfs -o size=64m,mode=1777 tmpfs {q(str(hide))} || exit 97",
        f"mkdir -p {q(str(base))} && mount --bind {stash}/b {q(str(base))} || exit 97",
        f"umount -l {stash} || exit 97",
        f"cd {q(str(workdir))} || exit 97",
        'exec "$@"',
    ])


def _wrap(cmd: list[str], base: Path, workdir: Path, gui: bool = False) -> list[str]:
    """Bọc lệnh của người dùng trong lớp cách ly mà máy hỗ trợ."""
    level, _ = _isolation()
    if level == "full" and not gui:     # GUI cần socket X11 trong /tmp nên chỉ dùng chặn mạng
        return ["unshare", *_ns_flags(), "sh", "-c", _script(base, workdir), "sh", *cmd]
    if level in ("full", "net") and config.BLOCK_NETWORK:
        return ["unshare", "-rn", *cmd]
    return cmd


_warned = False


def _check_isolation() -> str | None:
    """Trả về lỗi nếu cấu hình yêu cầu cách ly mà máy không làm được; ngược lại cảnh báo 1 lần."""
    global _warned
    level, note = _isolation()
    if level == "full":
        return None
    if config.REQUIRE_ISOLATION:
        return f"SANDBOX_REQUIRE_ISOLATION=1 nhưng máy không cách ly đầy đủ được: {note}"
    if not _warned:
        _warned = True
        print(f"[sandbox] CẢNH BÁO: cách ly yếu (mức {level}): {note}. "
              f"Code người dùng có thể đọc file/tiến trình của máy chủ. Hãy chạy trong Docker.", file=sys.stderr)
    return None


def _kill_group(proc: subprocess.Popen) -> None:
    """Giết tiến trình và mọi tiến trình con của nó (cả nhóm)."""
    if IS_POSIX:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass                             # đã chết rồi thì thôi
    else:                                    # Windows: taskkill /T giết cả cây tiến trình con
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        try:
            proc.kill()
        except OSError:
            pass
    proc.wait()


def _read(path: Path) -> str:
    """Đọc tối đa OUTPUT_LIMIT byte của file output."""
    with open(path, "rb") as f:
        data = f.read(config.OUTPUT_LIMIT + 1)
    text = data[: config.OUTPUT_LIMIT].decode("utf-8", errors="replace")
    if len(data) > config.OUTPUT_LIMIT:
        text += "\n...[output bị cắt bớt]"
    return text


def _popen_kwargs(limits) -> dict:
    """Tham số Popen theo hệ điều hành: Linux đặt giới hạn + nhóm tiến trình riêng; Windows dùng nhóm tiến trình mới."""
    if IS_POSIX:
        return {"preexec_fn": limits,            # đặt giới hạn trước khi chạy
                "start_new_session": True}       # nhóm tiến trình riêng, để giết được cả nhóm
    return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}


def _execute(cmd, workdir, outdir, env, stdin, timeout, limits):
    """Chạy một lệnh (không có giao diện). Trả về (exit_code, stdout, stderr, giây, quá_giờ)."""
    out_path, err_path = outdir / "stdout.txt", outdir / "stderr.txt"
    # Ghi output ra file (nằm NGOÀI thư mục làm việc) để in vô hạn cũng không làm đầy RAM
    with open(out_path, "wb") as out, open(err_path, "wb") as err:
        start = time.monotonic()
        proc = subprocess.Popen(
            cmd, cwd=workdir, env=env,
            stdin=subprocess.PIPE, stdout=out, stderr=err,
            **_popen_kwargs(limits),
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
    if timed_out or (code is not None and code < 0 and -code in (_SIGXCPU, _SIGKILL)):
        return "timeout"                     # quá thời gian / hết giây CPU
    if (code is not None and code < 0 and -code == _SIGXFSZ) or "File too large" in stderr:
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
            **_popen_kwargs(limits),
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


# ------------------------------------------------------------------ các phần dùng chung
def safe_relpath(path: str) -> PurePosixPath:
    """Kiểm tra đường dẫn file do người khác đặt: phải là đường dẫn TƯƠNG ĐỐI và nằm trong thư mục làm việc."""
    p = PurePosixPath(str(path).replace("\\", "/"))
    if not str(path).strip() or p.is_absolute() or ".." in p.parts or "\0" in str(path):
        raise ValueError(f"Đường dẫn file không hợp lệ: {path!r}")
    return p


@contextmanager
def sandbox_dir(files: dict[str, str] | None = None):
    """Tạo thư mục tạm riêng (base/work) với các file cho trước; tự xoá khi xong. Trả về (base, workdir)."""
    config.RUN_DIR.mkdir(parents=True, exist_ok=True)
    base = Path(tempfile.mkdtemp(prefix="run_", dir=config.RUN_DIR))   # thư mục tạm riêng cho lần chạy này
    workdir = base / "work"                                            # code người dùng chỉ nằm ở đây
    workdir.mkdir()
    try:
        for rel, content in (files or {}).items():
            target = workdir / safe_relpath(rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        yield base, workdir
    finally:
        shutil.rmtree(base, ignore_errors=True)                        # luôn xoá thư mục tạm


def scrub_paths(text: str, base: Path, workdir: Path) -> str:
    """Bỏ đường dẫn thư mục tạm khỏi output: người học thấy `File "main.py"` thay vì đường dẫn của máy chủ."""
    for sep in ("/", "\\"):                  # Windows in đường dẫn với dấu \
        text = text.replace(f"{workdir}{sep}", "").replace(f"{base}{sep}", "")
    return text.replace(str(workdir), ".").replace(str(base), ".")


def run_command(cmd: list[str], base: Path, workdir: Path, *, stdin: str = "", time_limit: float | None = None,
                memory_mb: int | None = None, extra_env: dict | None = None) -> RunResult:
    """Chạy 1 lệnh trong lớp cách ly, giữ nguyên các giới hạn. Dùng cho cả run_code lẫn máy chủ /run."""
    err = _check_isolation()
    if err:
        return RunResult("internal_error", stderr=err)
    limit = config.TIME_LIMIT if time_limit is None else time_limit
    env = _safe_env(workdir, extra=extra_env)
    code_, out, err, t, timed_out = _execute(_wrap(cmd, base, workdir), workdir, base, env, stdin,
                                             limit, _make_limits(limit, memory_mb))
    out, err = scrub_paths(out, base, workdir), scrub_paths(err, base, workdir)
    if code_ == 97 and not out and not err:
        return RunResult("internal_error", stderr="Không dựng được môi trường cách ly (mount namespace)", time=t)
    if code_ is not None and code_ < 0 and not err.strip():
        # bị hệ điều hành giết mà không in lỗi gì (vd segfault C++): ghi tên tín hiệu cho dễ hiểu
        try:
            err = f"Chương trình bị dừng bởi tín hiệu {signal.Signals(-code_).name}"
        except ValueError:
            err = f"Chương trình bị dừng đột ngột (mã {code_})"
    return RunResult(_classify(code_, err, timed_out), out, err, code_, t)


def resolve_python(python: str | None) -> str:
    return python or config.PYTHON


# ------------------------------------------------------------------ hàm chính
def run_code(code: str, language: str, stdin: str = "", gui: bool = False,
             build_flags: list[str] | None = None, *, files: dict[str, str] | None = None,
             time_limit: float | None = None, python: str | None = None,
             src_name: str | None = None, extra_env: dict | None = None) -> RunResult:
    """Chạy `code` viết bằng `language` trong sandbox.

    stdin       : dữ liệu nhập cho chương trình
    gui         : True nếu là chương trình có cửa sổ (vd imgui, Swing)
    build_flags : cờ thêm khi biên dịch, vd ["-lglfw", "-lGL"] cho imgui
    files       : file phụ đặt cạnh bài làm {"đường/dẫn": "nội dung"} (dữ liệu mẫu, module phụ...)
    time_limit  : giây chạy tối đa (mặc định SANDBOX_TIME_LIMIT)
    python      : python riêng (venv đúng phiên bản thư viện); mặc định SANDBOX_PYTHON
    src_name    : tên file lưu code (chỉ Python/JS; mặc định main.py / main.js)
    """
    try:
        lang = get_language(language)
    except ValueError as e:
        return RunResult("internal_error", stderr=str(e))
    if gui and not IS_POSIX:
        return RunResult("internal_error", stderr="Chế độ gui=True cần Linux (Xvfb); trên Windows hãy dùng WSL.")
    py = resolve_python(python)
    if lang.name == "python" and not (os.access(py, os.X_OK) and Path(py).is_file()):
        return RunResult("internal_error", stderr=f"Không tìm thấy Python của sandbox: {py} "
                                                  f"(kiểm tra SANDBOX_PYTHON trong .env)")
    src = lang.source_name(code)                       # main.py / main.cpp / Main.java
    if src_name and lang.name in ("python", "javascript"):
        src = str(safe_relpath(src_name))
    all_files = {**(files or {}), src: code}           # file của người học luôn thắng file phụ cùng tên
    try:
        with sandbox_dir(all_files) as (base, workdir):
            values = {"src": src, "exe": str(workdir / ("main.exe" if not IS_POSIX else "main")), "cls": Path(src).stem, "mem": config.MEMORY_MB, "python": py}

            # ---- Bước 1: biên dịch (C++/Java) ----
            if lang.compile_cmd:
                cmd = [p.format(**values) for p in lang.compile_cmd] + list(build_flags or [])
                r = run_command(cmd, base, workdir, time_limit=config.COMPILE_TIME_LIMIT, memory_mb=None,
                                extra_env=extra_env)                      # trình biên dịch cần nhiều RAM
                if r.status == "internal_error":
                    return r
                if r.status != "ok":                                      # gồm cả quá giờ
                    r.stderr = r.stderr or "Biên dịch quá thời gian"
                    return RunResult("compile_error", r.stdout, r.stderr, r.exit_code, r.time)

            # ---- Bước 2: chạy ----
            cmd = [p.format(**values) for p in lang.run_cmd]
            mem = config.MEMORY_MB if lang.limit_memory else None
            if gui:
                limits = _make_limits(config.GUI_WAIT + config.TIME_LIMIT, mem)
                return _run_gui(_wrap(cmd, base, workdir, gui=True), workdir, stdin, limits)
            return run_command(cmd, base, workdir, stdin=stdin, time_limit=time_limit, memory_mb=mem,
                               extra_env=extra_env)
    except Exception as e:                             # lỗi của chính sandbox, không phải của người dùng
        return RunResult("internal_error", stderr=f"{type(e).__name__}: {e}")
