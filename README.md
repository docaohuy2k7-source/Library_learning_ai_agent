# Library Learning Agent

Nền tảng học thư viện lập trình với **hai vai trò tách biệt**. Có kèm web demo (`study_agent/web.py` + giao diện **React** ở `src/frontend`, đăng nhập thật) chạy trên một máy: mentor tại `/mentor`, học viên tại `/student`.

```
MENTOR  cung cấp: tài liệu, thư viện, link repo, hướng dẫn môi trường, mini-project + test case
   │      AI research theo nguồn mentor đưa  ->  đề xuất LỘ TRÌNH (chỉ khung: chương, bài, mục tiêu, thời lượng)
   │      mentor chỉnh sửa lộ trình  ->  kiểm tra (review)  ->  xuất bản  =  KHÓA HỌC (có mã tham gia)
   ▼
LEARNER tham gia bằng mã  ->  chưa có nội dung nào được sinh
          mở bài N  ->  AI sinh ĐÚNG bài N (lý thuyết, ví dụ, bài tập, quiz)
          quiz đạt (TB >= 3,5 sao)  ->  mở bài N+1;  điểm yếu bài trước được đưa vào prompt bài sau
          hết bài  ->  mở mini-project của mentor, chấm bằng test case của mentor, AI giải thích lỗi
```

| Gói | Vai trò |
|---|---|
| `course/` | Mô hình dữ liệu, lưu trữ JSON, `MentorService` và `LearnerService` (phân quyền theo vai trò) |
| `learning_path/outline.py` | `build_outline` (đề xuất), `OutlineEditor` (mentor sửa, nguyên tử), `validate_outline` |
| `learning_path/feedback.py` | Chẩn đoán lỗi mini-project, gợi ý 4 bậc, kiểm tra đầu ra LLM; `HttpSandbox` |
| `learning_path/schedule_scheduler.py` | Xếp lộ trình vào khung giờ rảnh hằng tuần của người học |
| `study_agent/roadmap.py` | `RoadmapGenerator`: research theo repo/tài liệu mentor đưa -> outline |
| `study_agent/writer.py` | `QwenWriter`: sinh một bài theo yêu cầu từ căn cứ đã lưu trong khóa |
| `study_agent/cli.py` | CLI `mentor ...` / `learner ...` (xem docstring) |
| `library_research/` | Research API của thư viện (mô tả bên dưới) |

## Quy tắc chính

* **Mentor quyết định nội dung, AI đề xuất.** Lộ trình AI tạo ra có thể sửa hết (đổi tên, thời lượng, mục tiêu, ghi chú cho AI, thêm/xóa/di chuyển bài và chương). Tạo lại không được ghi đè chỉnh sửa của mentor nếu không `overwrite=True`.
* **Chặn xuất bản khi thiếu:** chưa có bài, mini-project thiếu đề/test, test sai cú pháp, API của mini-project chưa có bài nào dạy, chưa có hướng dẫn môi trường. Cảnh báo (không chặn): thiếu lời giải mẫu, chưa ghim đúng phiên bản thư viện, bài thiếu căn cứ research.
* **Khóa đã xuất bản bị khóa cấu trúc** (lộ trình, mini-project) vì có người đang học. Tài liệu và hướng dẫn môi trường vẫn sửa được; muốn sửa lớn thì `duplicate`.
* **Chỉ mentor dùng LLM để soạn bài.** Mentor bấm "Tạo nội dung bằng AI" cho từng bài (`MentorService.generate_lesson`, một lần gọi cho đúng bài đó), xem trước, sửa tay (`save_lesson`) rồi học viên mới nhận được. Học viên `start_lesson` chỉ nhận **bản chụp** nội dung mentor đã duyệt, không gọi LLM; bài chưa tạo => `LessonNotGenerated` (HTTP 409, giao diện báo "Lesson haven't been generated, contact your mentor"). Có thể xuất bản khi chưa tạo hết bài và tạo bổ sung sau khi xuất bản.
* **Bài 0 (`L0`) do hệ thống dựng, không dùng LLM.** Khi mentor tạo khóa, app tự dựng môi trường sandbox (`POST /envs`, venv đúng phiên bản thư viện) và soạn Bài 0 dạy học viên cài cùng môi trường trên máy mình. Mentor không cấu hình sandbox trên web (`PUT /env` đã bỏ); trạng thái môi trường hiện ở lộ trình, có nút "Thử dựng lại".
* **Mini-project là một bài trong lộ trình.** Mentor tải lên file test (`.json`/`.py`), file đề bài (`.md`/`.txt`) và file đính kèm (PDF, DOCX, ZIP... tối đa 5 MB, lưu trên đĩa). Học viên tải đề về, làm trên web hoặc làm ở máy rồi **nộp file** (`submit_project_file`, kiểm tra đuôi file theo ngôn ngữ của khóa).
* **Người học không bao giờ nhận:** lời giải mẫu, đáp án quiz trước khi nộp, lời giải bài tập, code/giá trị mong đợi của test ẩn.
* **Sandbox:** `ProjectSpec` giờ mang theo `tests`, `files`, `environment` do mentor soạn; `HttpSandbox` gửi chúng trong `POST /run` (không gửi `reference_solution`). `tests_id` là mã băm của bộ test hiện tại.
* **Web demo:** `cd src && python -m study_agent.web --seed-demo --sandbox-url http://127.0.0.1:8000`, hoặc `docker compose up -d --build`; xem `DOCKER.md` mục 4b.
* **Docker:** `docker compose up -d --build sandbox` rồi `docker compose run --rm app --mock mentor list`; cài Docker và demo trên máy cá nhân: xem `DOCKER.md`.
* **Chạy sandbox thật (không Docker):** `cd src/lib-sandbox && python -m sandbox serve` rồi truyền `--sandbox-url http://127.0.0.1:8000` cho `check-tests` / `submit` (chi tiết, cách tạo venv đúng phiên bản và giới hạn: `src/lib-sandbox/README.md`).
* **Kiểm tra test của mentor:** `MentorService.validate_tests_against_reference` chạy lời giải mẫu qua sandbox; mọi test phải đạt.

## Chạy thử

```
cd src && pip install -e ".[test]" && pytest
export FIT_API_KEY=...        # chỉ cần cho bước AI; thêm --mock để chạy không LLM
python -m study_agent --store data mentor create --user m1 --title "Pandas cơ bản" --library pandas --language python --version 2.2.2
python -m study_agent --store data mentor material --user m1 --course <id> --kind repo --title Repo --url https://github.com/pandas-dev/pandas
python -m study_agent --store data mentor project --user m1 --course <id> --file miniproject.json
python -m study_agent --store data mentor roadmap --user m1 --course <id>
python -m study_agent --store data mentor edit --user m1 --course <id> --ops ops.json   # [{"op":"rename_lesson","id":"L1","title":"..."}]
python -m study_agent --store data mentor publish --user m1 --course <id>
python -m study_agent --store data learner join --user l1 --code ABC123
python -m study_agent --store data learner start --user l1 --enrollment <eid> --lesson L1
```

Giao diện `index.html` ở thư mục gốc là bản cũ của luồng sinh cả khóa, chưa được cập nhật.

### Giao diện React (`src/frontend`)
Vite + React 18 + React Router, hai ứng dụng một trang (`mentor`, `student`) dùng chung `src/common` (API, đăng nhập, tô màu cú pháp, ô nhập code). Build ra `study_agent/web_static/` để máy chủ Python phục vụ.
```bash
cd src/frontend && npm install
npm run build        # ra study_agent/web_static (đã có sẵn bản build trong repo)
npm test             # vitest
npm run dev          # http://localhost:5173/mentor, proxy /api -> 127.0.0.1:8080
```
Luồng học viên: `/student` (thẻ các khóa đã tham gia + thẻ "+" nhập mã) -> `/student/courses/<eid>` (thông tin khóa, thanh "Tổng quan | Bản đồ | Mini-project") -> `map`, `lessons/<Lx>`, `checkpoints/<id>`, `project`; hồ sơ ở `/student/profile` (mở từ menu avatar).

Luồng mentor: `/mentor` (thẻ các khóa + thẻ "+") -> `/mentor/courses/new` -> `/mentor/courses/<id>` (lộ trình, có thanh "Lộ trình | Chấm bài") -> `lessons/<Lx>` (tạo/sửa nội dung bài), `project` (mini-project), `grading`; hồ sơ ở `/mentor/profile` (menu avatar). Mọi màn hình đều có đường dẫn riêng (mở thẳng, F5, Back đều hoạt động).

---

## library_research

Builds a version-specific, evidence-backed inventory of a library's public API for the roadmap agent.
It answers *what exists, in which revision, and what evidence supports it*. The planner decides what to teach.

```python
from library_research import LibraryResearcher

result = LibraryResearcher().research(
    "imgui", "C++", version="1.91.0", repository="ocornut/imgui", limit=20)

if result.status != "verified":
    raise RuntimeError([l.message for l in result.limitations])
result.export("imgui.json")
```

Command line: `python -m library_research imgui c++ --repository ocornut/imgui --version 1.91.0 -o imgui.json`

## Layout

| File | Responsibility |
|---|---|
| `models.py` | Data model: `ApiRecord`, `Evidence`, `SourceSet`, `ResearchResult`, `Limitation` |
| `util.py` | Language names, version comparison, symlink-safe file walking and reading |
| `net.py` | HTTP client: http/https only, no internal addresses, size cap, token only to `api.github.com` |
| `trust.py` | Which documentation hosts count as official, and doc/version matching |
| `repository.py` | Find and pin a repository; `Checkout`, a temporary clone that deletes itself |
| `manifest.py` | Package manifests (pyproject, package.json, CMake, vcpkg, pom, ...) and API-root detection |
| `extractors/` | `python.py` (ast), `cpp.py` (headers, export macros), `javascript.py`, `java.py`, plus shared `base.py` and `treesitter.py` |
| `docs.py` | Documentation excerpts, stored as evidence per page |
| `usage.py` | Real usage mined from the library's own tests, examples and tutorials |
| `ranking.py` | Evidence filter, scoring with written reasons, stages, lifecycle partners |
| `researcher.py` | `LibraryResearcher`: runs the pipeline and owns cleanup |

## Cloned repositories are temporary

* A clone made by `research()` lives in a fresh directory, under `workdir` or the system temp dir.
  It is **deleted when `research()` returns or raises**, including after a failed clone.
* Results stay usable afterwards. Every record and piece of code evidence carries a permalink pinned to
  the commit (`https://github.com/<owner>/<repo>/blob/<commit>/<path>#L<line>`).
  In the result, `source_root` is set to `None` and `checkout_removed` to `True`.
* `keep_checkout=True` keeps the clone as a cache keyed by repo@ref and reuses it on later runs.
* Directories you pass as `source_root`, and installed packages, are never modified or deleted.
* A repository found only by GitHub search is not cloned unless you pass `repository=` or `allow_search_match=True`.
* Clones use `core.symlinks=false`, and every file walk skips symlinks, so a repository cannot point the
  extractor at files outside itself.

## Tests

```
pip install -e ".[treesitter,test]"
pytest
```

The tests run offline: HTTP is mocked, and clones use a fake resolver or a local git origin.
Tree-sitter tests are skipped if a grammar package is not installed.
