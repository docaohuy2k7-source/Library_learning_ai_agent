# Cách giao diện React thay thế HTML

## 1. Trước và sau
| | Bản MVP | Bản React |
|---|---|---|
| Giao diện | `mentor.html`, `student.html`, `mentor.js`, `student.js`, `common.js` (chuỗi HTML nối bằng template string, `innerHTML`, `onclick="..."`) | `src/frontend/` (Vite + React 18 + React Router 6) |
| Trạng thái | Một object toàn cục `S`, sau mỗi thay đổi gọi `render()` vẽ lại cả trang | `useState` / `useReducer` / Context, React chỉ vẽ lại phần đổi |
| Điều hướng | Biến `S.tab`, không có URL riêng cho từng màn hình | URL thật: `/mentor/courses/<id>/lessons/L1`... (mở trực tiếp, F5 không mất chỗ, nút Back hoạt động) |
| Chống XSS | Phải nhớ gọi `esc()` ở mọi chỗ | React tự escape; chỉ còn `Md` dựng đoạn văn/khối code từ nội dung AI bằng phần tử React, không dùng `dangerouslySetInnerHTML` |
| Máy chủ Python | Phục vụ file HTML | Phục vụ **bản build**: 2 trang vỏ + file JS/CSS có hash. API JSON **giữ nguyên** |

## 2. Cấu trúc
```
src/frontend/
  mentor.html, student.html      # 2 điểm vào (vỏ HTML rỗng: <div id="root">)
  vite.config.js                 # multi-page build -> ../study_agent/web_static
  src/common/                    # dùng chung: api.js, auth.jsx, ui.jsx, highlight.js, code.jsx, confetti.js
  src/mentor/                    # App.jsx (routes), CourseList, CreateCourse, CourseLayout, Roadmap, LessonPage, ProjectPage, Grading, Materials
  src/student/                   # App.jsx (routes), state.jsx, Home, MapPage, LessonPage, Quiz, CheckpointPage, ProjectPage, Profile
  src/__tests__/                 # vitest + Testing Library
```
Hai ứng dụng tách nhau (cookie phiên riêng `ll_mentor` / `ll_learner`, vai trò riêng) nhưng dùng chung `src/common`, nên Vite tách code chung thành một chunk.

## 3. Từng phần của HTML cũ được chuyển thế nào
* **Các hàm `CO()`, `OV()`, `ROAD()`, `PJ()`, `RV()`... trả chuỗi HTML** -> thành component: `CourseList`, `Roadmap`, `ProjectPage`, `Grading`...
* **`S.xxx` + `render()`** -> state cục bộ trong component (ví dụ bản nháp mini-project là `useState` trong `ProjectPage`) hoặc Context dùng chung (`CourseProvider` giữ khóa đang chọn và tiến độ của học viên; `AuthProvider` giữ người dùng đăng nhập).
* **`onclick="fn()"`, `oninput`** -> `onClick`, `onChange`; không còn hàm toàn cục.
* **`act(() => GET(...))` + toast** -> `useAct()` / `useToast()`; `fetch` gói trong `common/api.js` (phát sự kiện "unauthorized" để quay về màn đăng nhập khi hết phiên).
* **Tab "Khóa học/Tổng quan/Tài liệu/Lộ trình/Môi trường/Mini-project/Chấm bài"** -> `react-router`: `/mentor` (danh sách), `/mentor/courses/new`, `/mentor/courses/:cid` (lộ trình), `.../lessons/:lid`, `.../project`, `.../grading`. Tab "Tổng quan" gộp vào đầu trang lộ trình; "Tài liệu" thành mục thu gọn trong lộ trình; "Môi trường" bỏ khỏi giao diện (agent tự dựng, xem Bài 0).
* **CSS** trong thẻ `<style>` của HTML cũ được tách nguyên văn ra `mentor.css`, `student.css` (nên diện mạo giữ nguyên), thêm `extra.css` cho phần mới và `code.css` cho tô màu cú pháp.

## 4. Máy chủ phục vụ React thế nào (`study_agent/web.py`)
1. `npm run build` ghi `mentor.html`, `student.html` và `assets/*.js|css` (tên có hash) vào `study_agent/web_static/`.
2. Máy chủ trả `mentor.html` cho mọi đường dẫn bắt đầu bằng `/mentor` và `student.html` cho `/student` (SPA fallback), nên mở thẳng `/mentor/courses/abc/lessons/L1` hoạt động. `BrowserRouter` dùng `basename="/mentor"` / `"/student"`.
3. `/assets/*` được cache lâu (`immutable`) vì tên file có hash.
4. `/mentor.html`, `/student.html` cũ tự chuyển hướng (302) sang `/mentor`, `/student`.
5. Chưa build thì máy chủ trả 503 kèm hướng dẫn `npm run build`. Dockerfile có giai đoạn Node tự build.

## 4b. Bảng đường dẫn (direct link)
| Vai trò | Đường dẫn | Màn hình |
|---|---|---|
| Mentor | `/mentor` | thẻ các khóa + "+" |
| | `/mentor/courses/new` | tạo khóa |
| | `/mentor/courses/<id>` | lộ trình (trang chính của khóa) |
| | `/mentor/courses/<id>/lessons/<Lx>` | tạo/sửa nội dung bài (L0 = bài môi trường) |
| | `/mentor/courses/<id>/project` | mini-project |
| | `/mentor/courses/<id>/grading` | chấm bài |
| | `/mentor/profile` | hồ sơ (menu avatar) |
| Học viên | `/student` | thẻ các khóa đã tham gia + "+" |
| | `/student/courses/<eid>` | thông tin khóa |
| | `/student/courses/<eid>/map` , `/project` | bản đồ, mini-project |
| | `/student/courses/<eid>/lessons/<Lx>` , `/checkpoints/<id>` | bài học, bài kiểm tra nhỏ |
| | `/student/profile` | hồ sơ (menu avatar) |

## 5. Tính năng mới dựng trên React
* **Màn hình chính mentor:** lưới thẻ khóa (tên, thư viện/phiên bản, trạng thái, mã tham gia, tiến độ soạn bài, số học viên) + thẻ "+" dẫn tới trang tạo khóa.
* **Lộ trình là trung tâm:** thanh điều hướng trong khóa chỉ có "Lộ trình" và "Chấm bài". Bài 0, các bài, mini-project đều là dòng trong lộ trình; bấm vào bài để Tạo bằng AI / chỉnh sửa / xem trước.
* **Tô màu cú pháp:** `common/highlight.js` (bộ tách token viết tay, không thêm thư viện, có test khôi phục đúng 100% văn bản) + `CodeEditor` (textarea trong suốt đè lên `<pre>` đã tô màu; hỗ trợ Tab, Shift+Tab, tự thụt dòng). Dùng ở bài tập, mini-project của học viên và các ô code của mentor.
* **Nộp mini-project bằng file:** nút "Chọn file và nộp" đọc file ở trình duyệt rồi gọi `POST /api/learner/enrollments/<id>/submit-file`.

## 6. Kiểm chứng
* `cd src && python -m pytest` -> 44 test (gồm test học viên không bao giờ gọi LLM, quyền tải file đính kèm, 409 khi bài chưa tạo).
* `cd src/frontend && npm test` -> 9 test (tô màu, CodeEditor, escape nội dung AI, thông báo bài chưa tạo).
* Đã chạy thật trên trình duyệt (Playwright/Chromium): thẻ "+", tạo khóa, lộ trình, tạo/sửa/xem trước bài, tải file test và PDF lên, thông báo bài chưa tạo ở phía học viên, nộp file mini-project.
