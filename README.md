# LibLearn – Library Learning AI Agent

LibLearn giúp mentor xây một khóa học về **một thư viện lập trình cụ thể** (ví dụ pandas 2.2.2) và giúp học viên học nó theo lộ trình, với bài giảng, bài tập code chạy thật và mini-project cuối khóa.
AI nghiên cứu mã nguồn và tài liệu của thư viện để đề xuất lộ trình và soạn bài; mentor duyệt, sửa rồi xuất bản.

- **Trang giới thiệu:** <!-- TODO: thay bằng link GitHub Pages, vd https://docaohuy2k7-source.github.io/Library_learning_ai_agent/ --> _(đang cập nhật)_
- **Hướng dẫn cài đặt nhanh:** [Cài đặt và chạy](#cài-đặt-và-chạy)

<!-- TODO: thêm ảnh chụp màn hình, vd docs/assets/screenshot-mentor.png -->

---

## Thành viên

<!-- TODO: điền họ tên, MSSV và phần phụ trách của từng thành viên. -->

| Họ và tên | MSSV | Vai trò / phần phụ trách | GitHub |
|---|---|---|---|
| Đỗ Cao Gia Huy | 25127057 |  Truy xuất thông tin (nghiên cứu thư viện) | [@docaohuy2k7-source](https://github.com/docaohuy2k7-source) |
| Nguyễn Gia Huy | 25127351 | Xây dựng lộ trình học tập | [@NgHuy-us](https://github.com/NgHuy-us) |
| Võ Trần Thái Sơn | 25127492 | Kiểm chứng (sandbox, chạy và chấm code) | [@VTTS1210](https://github.com/VTTS1210) |
| Ngũ Hoàng Cường | 25127285 | Xây dựng lộ trình học tập | [@hoangcuong22112007-oss](https://github.com/hoangcuong22112007-oss) |
| Nguyễn Minh Trí | 25127528 | Giao diện và tích hợp hệ thống | [@dngmtri-dev](https://github.com/ngmtri-dev) |
| Võ Văn Vọng | 25127251 | Kiểm chứng (sandbox, chạy và chấm code) | [@vovong951-web](https://github.com/vovong951-web) |
**Môn học:** Tư duy tính toán · **Lớp:** 25C07 · **Giảng viên hướng dẫn:** Võ Nhật Tân · **Trường:** Trường ĐH Khoa học Tự nhiên, ĐHQG-HCM

---

## Tính năng chính

**Mentor** (`/mentor`)
- Tạo khóa học cho một thư viện và phiên bản cụ thể; AI đề xuất lộ trình (chương, bài, mục tiêu, thời lượng), mentor sửa toàn bộ.
- Tạo nội dung từng bài bằng AI (giải thích, ví dụ, quiz, bài tập code), xem trước, sửa tay rồi xuất bản. **Chỉ mentor dùng AI**; học viên không gọi AI.
- Mini-project cuối khóa: mentor tải lên đề bài, file test (io / pytest) và file đính kèm.
- **Cập nhật khóa đã xuất bản** mà không cần nhân bản: thêm bài/chương mới, hoặc tạo *bản cập nhật* của một bài (bài mới đặt ngay sau bài cũ, có nhãn và thời gian), rồi công bố kèm lời nhắn cho học viên.
- Chấm bài mini-project, xem tiến độ học viên.

**Học viên** (`/student`)
- Tham gia khóa bằng mã; bài học mở khóa dần (đạt quiz trung bình từ 3,5 sao).
- Bài 0 hướng dẫn dựng đúng môi trường; hệ thống tự dựng sandbox, học viên không phải cấu hình.
- Mỗi bài chia 3 bước: **Bài giảng → Thực hành → Luyện tập**. Khi làm luyện tập, bài giảng bị ẩn; câu sai có nút dẫn về đúng đoạn bài giảng.
- Ô viết code có tô màu cú pháp; code chạy trong sandbox cách ly, AI giải thích lỗi và gợi ý theo bậc.
- Nhận thông báo khi mentor cập nhật khóa; bản cập nhật của bài cũ mở được ngay.
- Nền sáng/tối lưu theo tài khoản.

---

## Cài đặt và chạy

### Cách 1: Docker (khuyên dùng)

Cần [Docker Desktop](https://www.docker.com/products/docker-desktop/).

```bash
git clone https://github.com/docaohuy2k7-source/Library_learning_ai_agent.git
cd Library_learning_ai_agent
cp .env.example .env          # Windows: copy .env.example .env
# mở .env, điền FIT_API_KEY (để trống = chế độ offline: bài soạn theo mẫu, không dùng AI)
docker compose up -d --build
```

Mở trình duyệt:
- Mentor: http://127.0.0.1:8080/mentor
- Học viên: http://127.0.0.1:8080/student
- Kiểm tra sandbox: http://127.0.0.1:8000/health (phải thấy `"isolation": {"level": "full", ...}`)

Tài khoản demo (bật bằng `SEED_DEMO=1`):

| Vai trò | Email | Mật khẩu |
|---|---|---|
| Mentor | `mentor@liblearn.demo` | `Mentor#2026` |
| Học viên | `hocvien@liblearn.demo` | `HocVien#2026` |

Dừng: `docker compose down`. Chi tiết, chia sẻ image qua Docker Hub và xử lý lỗi: [DOCKER.md](DOCKER.md).

### Cách 2: Chạy bằng Python (không Docker)

Cần Python ≥ 3.10. Sandbox cách ly đầy đủ cần Linux (hoặc WSL).

```bash
cd src
pip install -e ".[test]"

# Terminal 1: sandbox (http://127.0.0.1:8000)
cd src/lib-sandbox && python -m sandbox serve --port 8000

# Terminal 2: web app (http://127.0.0.1:8080)
cd src && python -m study_agent.web --seed-demo --sandbox-url http://127.0.0.1:8000
```

Thêm `--offline` để chạy không cần API key. Giao diện React đã được build sẵn trong `src/study_agent/web_static`, nên không cần Node.js để chạy.

### Cấu hình (`.env`)

| Biến | Ý nghĩa |
|---|---|
| `FIT_API_KEY` | Khóa API của máy chủ AI. **Không commit, không đưa vào image.** |
| `FIT_BASE_URL`, `FIT_MODEL` | Dùng nhà cung cấp tương thích OpenAI khác (vd Gemini, Groq). Để trống = máy chủ FIT. |
| `FIT_STREAM`, `FIT_SPLIT_LESSON`, `FIT_NO_THINK` | Chống lỗi 502/504 khi sinh bài dài (mặc định bật). |
| `FIT_MAX_TOKENS` | Độ dài tối đa mỗi lần gọi AI (mặc định 1500). |
| `LESSON_QUIZ_COUNT`, `LESSON_EXERCISE_COUNT` | Số câu quiz / bài tập cho mỗi API trong bài. |
| `SANDBOX_LIBS` | Thư viện cài sẵn trong image sandbox, vd `pandas==2.2.2`. |
| `WEB_PORT`, `SANDBOX_PORT` | Cổng web (mặc định 8080) và sandbox (8000). |
| `SEED_DEMO` | `1` = tạo tài khoản và khóa demo. |

---

## Kiến trúc

```
Trình duyệt (React: /mentor, /student)
        │  JSON API, cookie phiên theo vai trò
        ▼
study_agent/web.py ──► course/ (MentorService, LearnerService, lưu JSON)
        │                 ├─► study_agent/roadmap.py + library_research/  (research thư viện → lộ trình)
        │                 ├─► study_agent/writer.py + fit_client.py       (AI soạn bài, chỉ mentor)
        │                 └─► learning_path/feedback.py                   (chẩn đoán lỗi, gợi ý)
        ▼
lib-sandbox (HTTP): dựng môi trường đúng phiên bản, chạy code học viên trong namespace cách ly
```

| Thư mục | Vai trò |
|---|---|
| `src/frontend/` | Hai ứng dụng React 18 + Vite (mentor, student); build vào `src/study_agent/web_static/` |
| `src/study_agent/` | Máy chủ web (`web.py`), CLI (`cli.py`), sinh lộ trình (`roadmap.py`), sinh bài (`writer.py`), client AI (`fit_client.py`) |
| `src/course/` | Mô hình dữ liệu khóa học, `MentorService`, `LearnerService`, mini-project, cập nhật khóa và thông báo |
| `src/learning_path/` | Khung lộ trình (`outline.py`), phản hồi lỗi (`feedback.py`), xếp lịch học |
| `src/library_research/` | Research API của thư viện (v4.0.0): mã nguồn, tài liệu, ví dụ → danh sách API có căn cứ. Xem [README riêng](src/library_research/README.md) |
| `src/lib-sandbox/` | Dịch vụ sandbox: dựng môi trường, chạy code cách ly, chạy test mini-project. Xem [README riêng](src/lib-sandbox/README.md) |
| `examples/demo/` | Mini-project và lời giải mẫu của khóa demo |

`index.html` ở thư mục gốc là giao diện thử nghiệm cũ, không còn dùng.

---

## Quy tắc chính

- **Mentor quyết định nội dung, AI chỉ đề xuất.** Tạo lại bằng AI không ghi đè bài mentor đã sửa nếu không chọn ghi đè.
- **Chặn xuất bản khi thiếu:** chưa có bài, mini-project thiếu đề hoặc test, test sai cú pháp, API của mini-project chưa được dạy. Có thể xuất bản khi chưa tạo hết nội dung bài; học viên mở bài chưa có nội dung sẽ thấy "Lesson haven't been generated, contact your mentor".
- **Khóa đã xuất bản chỉ được thêm, không sửa hay xóa bài cũ.** Bài đã có học viên mở thì giữ nguyên; muốn sửa thì tạo bản cập nhật ở trang "Cập nhật khóa học". Đạt quiz ở bản cập nhật được tính là đạt bài cũ.
- **Học viên không bao giờ nhận:** lời giải mẫu, đáp án quiz trước khi nộp, lời giải bài tập, test ẩn.
- **Bí mật:** `.env` không vào git (`.gitignore`) và không vào image Docker (`.dockerignore`).

---

## Kiểm thử

```bash
cd src && pip install -e ".[treesitter,test]" && pytest     # app + research module
cd src/lib-sandbox && pytest                                 # sandbox
cd src/frontend && npm ci && npm test                        # giao diện React (Vitest)
```

Sửa giao diện: `npm run dev` trong `src/frontend` để chạy thử, `npm run build` để build lại `web_static`.

---

## Giấy phép

Xem [LICENSE](LICENSE).
