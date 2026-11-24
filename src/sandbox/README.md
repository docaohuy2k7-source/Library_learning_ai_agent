# sandbox: chạy và kiểm tra code Python / Java / C++

Phần sandbox + environment (backend) của dự án Library_learning_ai_agent.

## Cài đặt (Linux / WSL)

```bash
pip install -r requirements.txt
cp .env.example .env            # điền GITHUB_TOKEN, SANDBOX_PYTHON...
```
Máy cần có `g++` và `javac`/`java` (JDK 17+).

### Môi trường thư viện đúng phiên bản (tự động)
Mỗi thư viện + phiên bản có **một venv riêng** trong `envs/` (ví dụ `envs/pandas-2.2.2`).
Sandbox tự tạo khi cần, tạo xong thì cache, lần sau dùng lại ngay. Bạn không cần tự tạo venv nữa.
- Khi chạy `plan`, sandbox đọc `library` + `version` trong plan rồi tạo/dùng venv tương ứng.
- Plan khác thư viện hoặc khác phiên bản thì dùng venv khác, không đụng nhau.
- Không ghi Python nào thì thử Python đang chạy, nếu thư viện chưa có bản cài sẵn cho nó
  (vd pandas 2.2.2 + Python 3.13) thì tự thử 3.12, 3.11, 3.10.
- Máy có `uv` thì tạo nhanh hơn rất nhiều (cài: `pip install uv`), không có thì dùng `venv` + `pip`.
- Cần mạng khi **tạo** môi trường. Khi **chạy** code người dùng thì mạng vẫn bị chặn.

Tuỳ chọn thêm trong plan JSON (planner không bắt buộc):
```json
"environment": {
  "pip_name": "scikit-learn",        // tên cài bằng pip nếu khác "library" (Pillow, opencv-python...)
  "python": "3.12",                  // ép phiên bản Python
  "extra_packages": ["numpy<2.1"],   // thư viện phụ cần cài cùng
  "install": false                   // không tạo môi trường (thư viện giả, thư viện chuẩn...)
}
```
Quản lý bằng tay:
```bash
python -m sandbox env create pandas 2.2.2 --python 3.12 --extra "numpy<2.1"
python -m sandbox env prepare plan.json     # tạo môi trường theo plan, in ra đường dẫn python
python -m sandbox env list
python -m sandbox env remove pandas-2.2.2
```
Muốn tắt tính năng này và dùng một python cố định: đặt `SANDBOX_AUTO_ENV=0` và `SANDBOX_PYTHON=...` trong `.env`,
hoặc chạy `python -m sandbox plan ... --no-env`.

## Dùng trong code của nhóm (gọi bằng hàm)

```python
from sandbox import verify_plan, check_submission

# 1) Kiểm tra JSON planner xuất ra
result = verify_plan(plan_dict)          # plan_dict = json.load(...)
result["plan"]      # plan y nguyên, nhưng mỗi lesson có "verified": true/false
result["report"]    # báo cáo: bài nào lỗi, lỗi gì, quiz nào đáp án sai, phiên bản có khớp không

# 2) Chấm code người học: lấy đúng môi trường của thư viện đang học
from sandbox import ensure_env, EnvSpec
env = ensure_env(EnvSpec.create("pandas", "2.2.2"))   # có rồi thì trả về ngay, không cài lại
env["ok"], env["python"], env["error"]                # python = file python của venv
r = check_submission(code, "python", [{"stdin": "1 2", "expected_output": "3"}],
                     python=env["python"])
r["verdict"]        # accepted / wrong_answer / compile_error / runtime_error / timeout ...

# Hoặc lấy spec thẳng từ plan: EnvSpec.from_plan(plan)  (None nếu plan "install": false)
```
Nên gọi `ensure_env` lúc tạo khoá học (hoặc lúc người học mở bài đầu tiên) để lần chấm bài không phải chờ cài đặt.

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
| internal_error | lỗi của sandbox (vd ngôn ngữ chưa hỗ trợ) |

## Giới hạn hiện tại
- Chỉ chạy trên Linux (dùng `resource`, `unshare`). Windows: chạy trong WSL hoặc Docker.
- Tự tạo môi trường mới làm cho thư viện **Python**. C++/Java cần cài sẵn thư viện trên máy và truyền `build_flags`.
- Plan do AI sinh ra nên tên thư viện có thể sai hoặc trùng tên gói lạ trên PyPI. Sandbox chỉ cài gói có sẵn bản wheel và kiểm tra định dạng tên/phiên bản, nhưng nên có người xem lại `library` trước khi chạy trên server.
- Code người dùng vẫn đọc được file hệ thống. Khi lên server, nên chạy cả project trong Docker.
- Tham số `gui=True` (mở cửa sổ trên màn hình ảo) là tuỳ chọn, mặc định tắt.
