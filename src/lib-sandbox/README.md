# sandbox: chạy và kiểm tra code Python / Java / C++ / JavaScript

Phần sandbox + environment (backend) của dự án Library_learning_ai_agent.
Có 2 cách dùng: **máy chủ HTTP `POST /run`** (app gọi qua `HttpSandbox`) và hàm/dòng lệnh (kiểm tra plan, chấm bài lẻ).

## Cài đặt (Linux, WSL, Windows)
```bash
python -m pip install pytest python-dotenv      # python-dotenv không bắt buộc: thiếu thì sandbox tự đọc .env
```
- **Linux / WSL (khuyên dùng):** đủ cách ly (`/health` báo `level: full`). Nếu project nằm ở `/mnt/c/...` vẫn chạy được.
- **Windows thuần:** chạy được nhưng **không cách ly** (không giới hạn RAM, không chặn mạng, code người dùng đọc được file
  của bạn); chỉ giới hạn được thời gian chạy. Dùng để phát triển/demo; chấm bài thật hãy dùng WSL hoặc Docker. Chế độ
  `gui=True` cần Linux. Tên venv trên Windows: `envs\\<lib>-<ver>\\Scripts\\python.exe` (tự được tìm thấy).
  Đặt `SANDBOX_REQUIRE_ISOLATION=1` để sandbox từ chối chạy khi máy không cách ly được.

## Chạy máy chủ cho app

```bash
python -m sandbox serve --port 8000          # hoặc SANDBOX_PORT trong .env
# phía app:
study-agent check-tests <course_id> --sandbox-url http://127.0.0.1:8000
study-agent submit ...                        --sandbox-url http://127.0.0.1:8000
```
| Đường dẫn | Việc |
|---|---|
| `POST /run` | chấm 1 bài nộp: nhận `code, tests_id, library, version, timeout_s, tests, files, environment` → trả `status, stdout, stderr, log_id, tests[]` (đúng `RunResult` trong `learning_path/feedback.py`) |
| `GET /health` | tình trạng + **mức cách ly** đang dùng (`full` là đủ; `net`/`none` = yếu, xem bên dưới) |
| `GET /logs/<log_id>` | xem lại bằng chứng 1 lần chạy (mã băm code, kết quả từng test; không lưu code) |

Test của mentor có 2 loại: `kind="pytest"` (hàm `test_*` nhận fixture `submission` = module của người học) và
`kind="io"` (chạy chương trình với `stdin`, so `stdout`). `files` được đặt cạnh bài làm. Ngôn ngữ lấy từ
`environment.language` hoặc đoán từ `environment.runtime` ("Python 3.12", "Node.js 18+", "JDK 17"...).
`log_id` **chỉ có khi code người học đã thực sự chạy** (lỗi môi trường => không có `log_id`, app sẽ không claim đã chạy).

### Môi trường đúng phiên bản thư viện
Chấm bằng sai phiên bản thì phản hồi sai, nên mỗi bài được chạy bằng Python có thư viện **đúng `version` của bài**:
1. venv `envs/<thư-viện>-<phiên-bản>/` nếu có (xem lệnh tạo bên dưới), nếu không thì
2. `SANDBOX_PYTHON`, nhưng sandbox **kiểm tra phiên bản đang cài**; không khớp => trả `status:"error"` kèm hướng dẫn
   (không chạy). Đặt `SANDBOX_STRICT_VERSION=0` để chỉ cảnh báo (trường `warnings`).
Dùng tên gói pip làm `library` (vd `scikit-learn`, không phải `sklearn`). Thư viện chuẩn của Python không bị kiểm tra.

## Cài đặt (Linux / WSL)

```bash
pip install -r requirements.txt
cp .env.example .env            # điền GITHUB_TOKEN, SANDBOX_PYTHON...
```
Máy cần có `g++` và `javac`/`java` (JDK 17+).

### Môi trường thư viện đúng phiên bản (quan trọng)
Code người dùng chạy bằng `SANDBOX_PYTHON`. Hãy tạo một venv riêng cài đúng phiên bản trong plan:
```bash
python3.12 -m venv envs/pandas-2.2.2        # tên thư mục = <thư-viện>-<phiên-bản>: máy chủ /run tự tìm thấy
envs/pandas-2.2.2/bin/pip install "pandas==2.2.2" "numpy<2.1" pyarrow tables pytest   # pytest để chạy test kind="pytest"
# (tuỳ chọn, cho CLI `plan`/`submit`) trong .env:
SANDBOX_PYTHON=envs/pandas-2.2.2/bin/python   # đường dẫn tương đối tính từ thư mục lib-sandbox
```
(pandas 2.2.2 chưa có bản cài sẵn cho Python 3.13, nên dùng Python 3.12.)

## Dùng trong code của nhóm (gọi bằng hàm)

```python
from sandbox import verify_plan, check_submission

# 1) Kiểm tra JSON planner xuất ra
result = verify_plan(plan_dict)          # plan_dict = json.load(...)
result["plan"]      # plan y nguyên, nhưng mỗi lesson có "verified": true/false
result["report"]    # báo cáo: bài nào lỗi, lỗi gì, quiz nào đáp án sai, phiên bản có khớp không

# 2) Chấm code người học
r = check_submission(code, "python", [{"stdin": "1 2", "expected_output": "3"}])
r["verdict"]        # accepted / wrong_answer / compile_error / runtime_error / timeout ...
```

## Dòng lệnh

```bash
python -m sandbox plan   plan.json --out-plan plan_verified.json --report report.json
python -m sandbox submit examples/exercise_example.json examples/solution_ok.py
python -m sandbox run    main.cpp
```

## Định dạng plan đang đọc

`library`, `version`, `chapters[].lessons[]`. Mỗi lesson có `code_example`, `quiz`, `verified`.
- `language` có thể đặt ở lesson, chapter hoặc gốc plan. Không có thì sandbox **tự đoán** từ code
  (`#include` → C++, `public class` → Java, còn lại → Python) và ghi `language_guessed: true` trong báo cáo.
- Câu quiz `type: "code_output"` có khối ```code``` sẽ được chạy để so với `answer` (chỉ báo cáo, không đổi `verified`).

## Trạng thái khi chạy

| status | nghĩa |
|---|---|
| ok | chạy xong, không lỗi |
| compile_error | lỗi biên dịch (C++/Java) |
| runtime_error | lỗi khi chạy (exception, chia 0, segfault...) |
| timeout | quá `SANDBOX_TIME_LIMIT` giây |
| memory_limit | quá `SANDBOX_MEMORY_MB` |
| output_limit | in/ghi ra quá nhiều |
| internal_error | lỗi của sandbox (vd ngôn ngữ chưa hỗ trợ, không tìm thấy Python, không cách ly được) |

## Cách ly (an toàn khi chạy code lạ)
Mỗi lần chạy: thư mục tạm riêng, giới hạn CPU/RAM/dung lượng file, **môi trường sạch** (không có `GITHUB_TOKEN`) và
`unshare` với: không mạng; **pid namespace** (không thấy/không giết được tiến trình máy chủ, thoát là cả cây tiến
trình chết); **/tmp riêng** (không để lại gì cho lần sau, không thấy thư mục của lượt chạy khác); **che file `.env*`**
(của sandbox và các thư mục cha) và `~/.ssh`, `~/.aws`, `~/.config/gh`... Output không lộ đường dẫn máy chủ.
Nếu máy không cho tạo namespace (vd Docker thiếu quyền) thì mức cách ly tụt xuống `net`/`none`: sandbox **in cảnh báo**
và `/health` báo rõ; đặt `SANDBOX_REQUIRE_ISOLATION=1` để từ chối chạy thay vì chạy trần. Trong Docker cần
`--security-opt seccomp=unconfined` (hoặc `--cap-add SYS_ADMIN`) để `unshare` hoạt động.

## Giới hạn hiện tại
- Đầy đủ giới hạn/cách ly chỉ có trên Linux (`resource`, `unshare`). Windows chạy được ở chế độ không cách ly (xem phần Cài đặt).
- Kiểm tra phiên bản tự động mới làm cho thư viện Python. C++/Java cần cài sẵn thư viện và truyền `build_flags`.
- Test `kind="pytest"`: code người học và pytest chạy chung 1 tiến trình (để có fixture `submission`), nên người cố tình
  phá có thể giả kết quả đạt. Test dùng để **chấm điểm/mở khoá** nên đặt `kind="io"` (chương trình chạy riêng, sandbox tự so output).
- Chưa giới hạn tổng dung lượng đĩa mà 1 lần chạy ghi ra (chỉ giới hạn từng file 10MB) và chưa giới hạn số tiến trình
  (fork bomb bị chặn bởi thời gian chờ + pid namespace). Khi lên server hãy chạy trong Docker có hạn mức đĩa/pids.
- Tham số `gui=True` (mở cửa sổ trên màn hình ảo) là tuỳ chọn, mặc định tắt; chế độ này chỉ chặn mạng (cần socket X11).

## Kiểm thử
```bash
python -m pytest tests -q      # cần pytest; có test chạy máy chủ thật qua HttpSandbox của app
```
