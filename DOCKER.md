# Chạy đồ án bằng Docker

## 0. Hiểu đúng đồ án đang có gì
Đồ án gồm **2 thành phần**:

| Thành phần | Là gì | Trong Docker |
|---|---|---|
| **sandbox** | Máy chủ HTTP (`POST /run`) chạy và chấm code người học | service `sandbox`, chạy liên tục |
| **app** | CLI `study_agent` (lệnh `mentor …` / `learner …`), lưu dữ liệu bằng **file JSON** (không có database) | service `app`, chạy từng lệnh rồi thoát |

Ngoài CLI, đồ án có **web demo** (`study_agent/web.py`): máy chủ nhỏ phục vụ giao diện React (`/mentor` và `/student`, build từ `src/frontend`), có
**đăng nhập thật** (mentor / học viên), gọi thẳng `MentorService`/`LearnerService` và sandbox. Xem mục 4b.

## 1. Cài Docker (Windows 10/11 + WSL2, giống máy của bạn)
1. **Bật ảo hóa:** Task Manager → Performance → CPU → "Virtualization: Enabled". Nếu "Disabled", bật trong BIOS (Intel VT-x / AMD SVM).
2. **Cài WSL2:** mở PowerShell bằng quyền Admin, chạy `wsl --install`, khởi động lại máy, tạo user/mật khẩu cho Ubuntu.
3. **Cài Docker Desktop:** tải ở <https://docs.docker.com/desktop/setup/install/windows-install/>, chạy installer, giữ ô **"Use WSL 2 instead of Hyper-V"**, khởi động lại nếu được hỏi.
4. Mở Docker Desktop, chấp nhận điều khoản, chờ góc dưới trái báo **"Engine running"**.
5. Docker Desktop → Settings → Resources → **WSL Integration** → bật cho bản Ubuntu của bạn → Apply.
6. Mở terminal Ubuntu (WSL) và kiểm tra:
   ```bash
   docker version
   docker compose version
   docker run --rm hello-world       # in ra "Hello from Docker!" là xong
   ```
Linux thuần: cài Docker Engine theo <https://docs.docker.com/engine/install/> (+ plugin compose), rồi bước 6.

## 2. Chuẩn bị
**Hãy để project trong ổ của WSL** (nhanh và không lỗi quyền), đừng chạy từ `/mnt/c/...`:
```bash
cp -r /mnt/c/Users/<tên>/Downloads/Liblearn_sandbox_fixed/Library_learning_ai_agent-main ~/liblearn
cd ~/liblearn
cp .env.example .env            # rồi sửa .env: FIT_API_KEY (nếu dùng AI), SANDBOX_LIBS (thư viện của khóa học)
mkdir -p data work              # để thư mục thuộc về bạn (container ghi vào đây)
cp examples/demo/* work/        # file mẫu: miniproject.json, env.json, solution_*.py
```
`SANDBOX_LIBS=pandas==2.2.2` làm sandbox dựng sẵn môi trường pandas đúng phiên bản. **Phải khớp `library`/`version` của khóa học**; muốn khóa khác thì thêm vào (cách nhau bằng dấu cách) rồi build lại.

> **Từ phiên bản này:** khi mentor tạo khóa, app tự nhờ sandbox dựng venv đúng `library==version` (`POST /envs`, bật mặc định bởi `SANDBOX_ALLOW_PROVISION=1`) và soạn Bài 0 hướng dẫn học viên cài cùng môi trường. Mentor không cấu hình sandbox trên web. `SANDBOX_LIBS` chỉ còn là cách dựng sẵn lúc build image để khỏi chờ lần đầu; đặt `SANDBOX_ALLOW_PROVISION=0` nếu muốn cấm cài thêm lúc chạy.

## 3. Bật sandbox
```bash
docker compose up -d --build sandbox     # lần đầu build mất vài phút
docker compose ps                        # STATUS: healthy
curl http://127.0.0.1:8000/health        # "isolation": {"level": "full", ...} là tốt nhất
docker compose logs -f sandbox           # xem log (Ctrl+C thoát, không dừng sandbox)
docker compose down                      # tắt (dữ liệu trong ./data vẫn còn)
```
Nếu `level` không phải `full`, sandbox từ chối chạy code (vì `SANDBOX_REQUIRE_ISOLATION=1`) → xem mục 7.

## 4. Chạy app (mentor / learner)
Mọi lệnh có dạng `docker compose run --rm app [--mock] <mentor|learner> …` (dữ liệu nằm ở `./data`).
`--mock` = không gọi LLM; muốn dùng AI thật thì bỏ `--mock` và điền `FIT_API_KEY` trong `.env`.
Bước roadmap vẫn cần Internet (research GitHub/tài liệu). Tạo alias cho gọn: `alias sa='docker compose run --rm app --mock'`

```bash
# --- MENTOR ---
sa mentor create --user m1 --title "Pandas cơ bản" --library pandas --language python --version 2.2.2   # ghi lại "id"
CID=<id vừa tạo>
sa mentor material --user m1 --course $CID --kind repo --title Repo --url https://github.com/pandas-dev/pandas
sa mentor env      --user m1 --course $CID --file env.json
sa mentor project  --user m1 --course $CID --file miniproject.json
sa mentor roadmap  --user m1 --course $CID            # AI đề xuất lộ trình (cần Internet)
sa mentor review   --user m1 --course $CID            # lỗi chặn xuất bản / cảnh báo
sa mentor check-tests --user m1 --course $CID         # sandbox chạy lời giải mẫu qua test; [] = ổn
sa mentor publish  --user m1 --course $CID            # in ra join_code

# --- HỌC VIÊN ---
sa learner join  --user l1 --code <join_code>         # ghi lại "enrollment"
sa learner start --user l1 --enrollment <eid> --lesson L1
# …làm quiz (learner quiz), hết bài thì:
sa learner project --user l1 --enrollment <eid>
sa learner submit  --user l1 --enrollment <eid> --code-file solution_ok.py      # đạt
sa learner submit  --user l1 --enrollment <eid> --code-file solution_wrong.py   # sai: có giải thích lỗi
```
Dữ liệu là file JSON trong `./data/courses` và `./data/enrollments` (xem/xoá bằng tay được; xoá thư mục `data` = làm lại từ đầu).

## 4b. Chạy web demo (mentor + học viên trên cùng một máy)
```bash
cp .env.example .env            # điền FIT_API_KEY nếu có (không có vẫn chạy, ở chế độ offline)
mkdir -p data
docker compose up -d --build    # bật sandbox + web; lần đầu build vài phút
docker compose logs web | head  # xem tài khoản và mã khóa mẫu
```
Mở <http://127.0.0.1:8080/mentor> và <http://127.0.0.1:8080/student> (đường dẫn cũ `/mentor.html`, `/student.html` tự chuyển hướng) ở hai tab/cửa sổ của cùng một trình duyệt
(mỗi vai trò có cookie phiên riêng nên đăng nhập cùng lúc được). Tài khoản demo: `mentor@liblearn.demo / Mentor#2026`, `hocvien@liblearn.demo / HocVien#2026`.

Kịch bản demo gợi ý: mentor tạo khóa → thêm tài liệu → "AI đề xuất lộ trình" (cần Internet) hoặc "Lộ trình trống" rồi tự thêm bài
→ (môi trường và Bài 0 do hệ thống tự dựng) → mở từng bài để "Tạo nội dung bằng AI" và xem/sửa → mini-project + test (tải file lên được) → "Kiểm tra test bằng lời giải mẫu" → Xuất bản, lấy **mã tham gia** → học viên nhập mã, học bài, làm quiz
→ nộp mini-project (chấm bằng sandbox) → mentor vào "Chấm bài" chốt điểm và nhận xét. Muốn có sẵn dữ liệu để học viên vào ngay: `SEED_DEMO=1` (mặc định)
tạo "Khóa mẫu: pandas groupby", mã tham gia in ở `docker compose logs web`.

Không dùng Docker (máy đã có Python 3.10+): `cd src && python -m study_agent.web --seed-demo --sandbox-url http://127.0.0.1:8000`
(bật sandbox trước bằng `cd src/lib-sandbox && python -m sandbox serve`).

Chế độ AI: có `FIT_API_KEY` → bài học, đặt tên lộ trình và giải thích lỗi do LLM. Không có key → **offline**: bài học dựng từ mục tiêu mentor
đặt (có nhãn "Nội dung offline"), quiz đơn giản, không có giải thích lỗi bằng AI; mọi thứ khác (đăng nhập, quiz sao, sandbox, chấm của mentor) vẫn thật.
Roadmap bằng AI luôn cần Internet (research GitHub/tài liệu); mất mạng thì dùng "Lộ trình trống".

## 5. Demo trên máy cá nhân: làm được không?
**Được**, và không cần database. Cả sandbox (server) lẫn app (client CLI) chạy trên cùng máy bạn bằng
`docker compose`; sandbox chỉ mở cổng ở `127.0.0.1`, nên chỉ máy bạn gọi được. "Client" là trình duyệt mở mục 4b (hoặc các lệnh CLI ở mục 4).

Cho **máy khác xem demo** (cùng Wi-Fi hoặc qua Internet):
* Đừng mở cổng sandbox ra ngoài: nó **không có đăng nhập**, ai gọi được là chạy được code trên máy bạn.
* Cách an toàn: người xem chỉ thấy **giao diện của app**, còn sandbox giữ ở `127.0.0.1`. Web demo ở mục 4b chính là lớp đó: chỉ cổng 8080 của web được mở, sandbox nằm trong mạng nội bộ của compose.
* Nếu buộc phải chia sẻ tạm: dùng tunnel có xác thực (Cloudflare Tunnel Access, Tailscale) thay vì mở cổng router.

## 6. Giới hạn của web demo (nói thật để khỏi bất ngờ khi demo)
* Đăng nhập: 2 tài khoản dựng sẵn, **không có đăng ký/quên mật khẩu**. Phiên lưu trong bộ nhớ: khởi động lại máy chủ thì đăng nhập lại.
* Không có: ngân hàng bài tập có rating, điểm/xếp hạng, trang quản trị người dùng, tải file tài liệu lên (chỉ nhập link), mentor sửa lộ trình sau khi xuất bản (phải nhân bản).
* Nhận xét/điểm "chốt" của mentor lưu riêng (`data/reviews/`), **không** ảnh hưởng việc mở khóa hay trạng thái mini-project (do test của sandbox quyết định).
* Một máy chủ Python đơn giản cho vài người; không phải hệ thống để Internet truy cập.

## 7. Sự cố thường gặp
| Hiện tượng | Cách xử lý |
|---|---|
| `docker: command not found` trong WSL | Docker Desktop chưa chạy, hoặc chưa bật WSL Integration (mục 1, bước 5) |
| `/health` báo `level` khác `full` | Docker chặn `unshare`. Trong `docker-compose.yml`, mục `sandbox` → `security_opt`, bỏ dấu `#` ở dòng `apparmor=unconfined` (hay gặp trên Ubuntu thật), rồi `docker compose up -d --force-recreate sandbox` |
| Sandbox trả `Môi trường sandbox không khớp phiên bản…` | `SANDBOX_LIBS` trong `.env` chưa có đúng `library==version` của khóa → sửa và `docker compose build sandbox` |
| `Permission denied` khi ghi `./data` | Thư mục `data`/`work` tạo bằng quyền root hoặc project nằm ở `/mnt/c`. Xoá, `mkdir -p data work` bằng user thường trong ổ WSL |
| Port 8000 bận | Đặt `SANDBOX_PORT=8001` trong `.env` |
| Build sandbox rất lâu / nặng | Bỏ bớt `SANDBOX_LIBS`, đặt `SANDBOX_WITH_CPP=0` nếu khóa không dùng C++ |


## Lỗi 502 / 504 khi sinh bài bằng AI

`502 Bad Gateway` / `504 Gateway Time-out` đến từ máy chủ AI (nginx trước model), không phải lỗi key.
Từ bản này, app tự giảm lỗi đó bằng hai cách (bật mặc định, tắt bằng `0` trong `.env`):

- `FIT_STREAM=1`: nhận câu trả lời dạng stream, gateway không cắt request dài vì luôn có dữ liệu chạy về.
  Nếu máy chủ không hỗ trợ stream, app tự chuyển về request thường.
- `FIT_SPLIT_LESSON=1`: mỗi bài sinh bằng nhiều lần gọi ngắn: giải thích, code ví dụ, quiz theo lô 3 câu,
  từng bài tập một. Mỗi lần gọi bị giới hạn `FIT_MAX_TOKENS` (mặc định 1500) để xong trước giới hạn thời gian của máy chủ.
  Số câu/bài chỉnh bằng `LESSON_QUIZ_COUNT` và `LESSON_EXERCISE_COUNT`. Log của container in tiến độ: `[llm] ...: phần 3/7 (quiz lô 1/2)`.
  Phần nào lỗi thì bài bị đánh dấu *degraded*, phần đã sinh vẫn giữ để mentor xem; bấm sinh lại để thử tiếp.

- `FIT_NO_THINK=1`: tắt chế độ suy luận ẩn (thinking) của Qwen3, vốn làm mỗi request chậm vài phút.
  Nếu máy chủ không nhận trường `chat_template_kwargs`, app tự bỏ trường đó và chỉ giữ `/no_think` trong prompt.

Lỗi 504 chỉ được thử lại 1 lần (chờ ~15 giây) để không dồn request lên máy chủ đang quá tải.

## Lỗi "SANDBOX_REQUIRE_ISOLATION=1 nhưng máy không cách ly đầy đủ được ... chỉ chặn được mạng"

Docker mặc định che một số file trong `/proc` của container. Khi đó kernel không cho sandbox dựng `/proc` riêng
cho code người học (`unshare --mount-proc`), sandbox chỉ còn mức "net" và từ chối chạy code.
Cả hai file compose đã thêm cho container sandbox:

```yaml
security_opt:
  - seccomp=unconfined
  - systempaths=unconfined
```

Sau khi sửa: `docker compose up -d --force-recreate sandbox`, rồi mở http://127.0.0.1:8000/health, phải thấy `"level": "full"`.
Nếu chạy bằng `docker run`: thêm `--security-opt seccomp=unconfined --security-opt systempaths=unconfined`.
