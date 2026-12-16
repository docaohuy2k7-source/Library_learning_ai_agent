# Image của APP (CLI study_agent: mentor / learner). Build từ thư mục src/:  docker build -t liblearn-app src
# --- Giai đoạn 1: dựng giao diện React (Vite) thành các file tĩnh -------------------------------------
FROM node:22-slim AS web
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend ./
RUN npm run build            # -> /build/study_agent/web_static (xem vite.config.js)

# --- Giai đoạn 2: ứng dụng Python ------------------------------------------------------------------
FROM python:3.12-slim

# git: research_module clone repo của thư viện; ca-certificates: gọi HTTPS (API khoa FIT, GitHub)
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml ./
COPY library_research ./library_research
COPY learning_path ./learning_path
COPY course ./course
COPY study_agent ./study_agent
COPY --from=web /build/study_agent/web_static ./study_agent/web_static
# [treesitter]: phân tích API cho thư viện C++/JavaScript/Java
RUN pip install --no-cache-dir ".[treesitter]"

# Chạy bằng user thường (không phải root). Dữ liệu khóa học nằm ở /data (mount ra ngoài để không mất khi xóa container)
RUN useradd --create-home --uid 1000 app && mkdir /data /work && chown app /data /work
USER app
ENV LIBRARY_RESEARCH_CACHE_DIR=/data/.research_cache \
    PYTHONUNBUFFERED=1
WORKDIR /work
VOLUME ["/data"]

# docker compose run --rm app [--mock] mentor create --user m1 ...
ENTRYPOINT ["python", "-m", "study_agent", "--store", "/data"]
