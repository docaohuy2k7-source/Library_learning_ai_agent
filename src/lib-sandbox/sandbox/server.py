"""MÁY CHỦ HTTP của sandbox: nhóm LLM/app gọi vào đây (learning_path.feedback.HttpSandbox).

  POST /run          chấm 1 bài nộp (xem project_runner.py)  -> JSON RunResult
  GET  /health       tình trạng + mức cách ly đang dùng
  POST /envs         tự dựng venv đúng phiên bản thư viện (app gọi khi mentor tạo khóa)
  GET  /logs/<id>    xem lại bằng chứng của 1 lần chạy (log_id do /run trả về)

Chỉ dùng thư viện chuẩn (không cần Flask). Mặc định chỉ lắng nghe 127.0.0.1; muốn mở ra ngoài
(SANDBOX_HOST=0.0.0.0) thì đặt sau reverse proxy có xác thực và chạy cả sandbox trong Docker.
"""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import config
from .envs import provision_env
from .project_runner import BadRequest, read_log, run_project
from .runner import isolation_status

_slots = threading.BoundedSemaphore(max(1, config.WORKERS))     # tối đa WORKERS bài chấm cùng lúc


class Handler(BaseHTTPRequestHandler):
    server_version = "LibLearnSandbox/1.0"

    def log_message(self, fmt, *args):                          # log gọn, ra stderr
        print(f"[sandbox] {self.address_string()} {fmt % args}", file=sys.stderr)

    def _send(self, code: int, obj: dict, headers: dict | None = None) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _drain(self, length: int, cap: int = 16 * 1024 * 1024) -> None:
        """Đọc và bỏ phần body thừa (tối đa `cap` byte) mà không giữ trong RAM."""
        left = min(length, cap)
        while left > 0:
            chunk = self.rfile.read(min(65536, left))
            if not chunk:
                break
            left -= len(chunk)

    def do_GET(self):
        if self.path == "/health":
            self._send(200, {"status": "ok", "isolation": isolation_status(), "workers": config.WORKERS,
                             "python": config.PYTHON})
        elif self.path.startswith("/logs/"):
            entry = read_log(self.path[len("/logs/"):])
            self._send(200, entry) if entry else self._send(404, {"error": "Không có log này."})
        else:
            self._send(404, {"error": "Không có đường dẫn này. Dùng POST /run, GET /health, GET /logs/<id>."})

    def _envs(self):
        try:
            length = int(self.headers.get("Content-Length") or "")
            req = json.loads(self.rfile.read(min(length, 4096)) or b"null") if length <= 4096 else None
        except (ValueError, UnicodeDecodeError):
            req = None
        if not isinstance(req, dict):
            return self._send(400, {"error": "Body phải là JSON {library, version, language}."})
        try:
            self._send(200, provision_env(str(req.get("library", "")), str(req.get("version", "")), str(req.get("language", "python"))))
        except Exception as e:                                   # lỗi của chính sandbox
            self._send(500, {"error": f"{type(e).__name__}: {e}"})

    def do_POST(self):
        if self.path == "/envs":
            return self._envs()
        if self.path != "/run":
            return self._send(404, {"error": "Chỉ có POST /run và POST /envs."})
        try:
            length = int(self.headers.get("Content-Length") or "")
        except ValueError:
            return self._send(411, {"error": "Thiếu Content-Length."})
        if length > config.MAX_BODY_BYTES:
            self._drain(length)                                 # đọc bỏ để client nhận được 413 thay vì "broken pipe"
            self.close_connection = True
            return self._send(413, {"error": f"Request lớn quá {config.MAX_BODY_BYTES} byte."})
        try:
            req = json.loads(self.rfile.read(length) or b"null")
        except (ValueError, UnicodeDecodeError):
            return self._send(400, {"error": "Body không phải JSON hợp lệ."})
        if not _slots.acquire(timeout=config.MAX_TOTAL_SECONDS):   # đang quá tải
            return self._send(503, {"error": "Sandbox đang bận, thử lại sau."}, {"Retry-After": "5"})
        try:
            self._send(200, run_project(req))
        except BadRequest as e:
            self._send(400, {"error": str(e)})
        except Exception as e:                                   # lỗi của chính sandbox
            self._send(500, {"error": f"{type(e).__name__}: {e}"})
        finally:
            _slots.release()


def make_server(host: str | None = None, port: int | None = None) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer((host or config.HOST, config.PORT if port is None else port), Handler)
    srv.daemon_threads = True
    return srv


def serve(host: str | None = None, port: int | None = None) -> None:
    srv = make_server(host, port)
    iso = isolation_status()
    print(f"[sandbox] nghe tại http://{srv.server_address[0]}:{srv.server_address[1]}  (POST /run) "
          f"| cách ly: {iso['level']}" + (f" ({iso['note']})" if iso["note"] else ""), file=sys.stderr)
    host, port = srv.server_address[0], srv.server_address[1]
    print(f"[sandbox] Máy chủ đang chạy và chiếm cửa sổ này; Ctrl+C để dừng.\n"
          f"[sandbox] Muốn thử: mở MỘT TERMINAL KHÁC rồi chạy  curl http://{host}:{port}/health\n"
          f"[sandbox]           (PowerShell: Invoke-RestMethod http://{host}:{port}/health)", file=sys.stderr)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
