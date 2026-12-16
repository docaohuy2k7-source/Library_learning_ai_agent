# Image của SANDBOX (máy chủ POST /run). Build từ thư mục src/lib-sandbox/:
#   docker build -t liblearn-sandbox --build-arg LIBS="pandas==2.2.2" src/lib-sandbox
FROM python:3.12-slim

# Công cụ chạy code người học. Bật/tắt theo ngôn ngữ của khóa học để image nhẹ:
#   --build-arg WITH_CPP=1  (g++)   --build-arg WITH_JAVA=1  (JDK)   --build-arg WITH_NODE=1  (Node.js)
ARG WITH_CPP=1
ARG WITH_JAVA=0
ARG WITH_NODE=0
# util-linux: có lệnh `unshare`/`mount` để cách ly code người học
RUN set -eux; pk="util-linux ca-certificates"; \
    if [ "$WITH_CPP" = 1 ]; then pk="$pk g++"; fi; \
    if [ "$WITH_JAVA" = 1 ]; then pk="$pk default-jdk-headless"; fi; \
    if [ "$WITH_NODE" = 1 ]; then pk="$pk nodejs"; fi; \
    apt-get update; apt-get install -y --no-install-recommends $pk; \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app
RUN pip install --no-cache-dir pytest python-dotenv
COPY sandbox ./sandbox

# Thư viện của khóa học, MỖI thư viện một venv đúng phiên bản: envs/<thư-viện>-<phiên-bản>/ (sandbox tự tìm ra).
#   --build-arg LIBS="pandas==2.2.2 numpy==1.26.4"
ARG LIBS=""
RUN set -eux; mkdir -p envs; \
    for spec in $LIBS; do \
        name="${spec%%==*}"; ver="${spec##*==}"; \
        python -m venv "envs/$name-$ver"; \
        "envs/$name-$ver/bin/pip" install --no-cache-dir "$spec" pytest; \
    done

# Chạy bằng user thường; logs/ là nơi lưu bằng chứng log_id
RUN useradd --create-home --uid 1000 sandbox && mkdir -p logs && chown sandbox logs envs
USER sandbox
# Trong container phải nghe 0.0.0.0 (compose chỉ mở cổng ra 127.0.0.1 của máy bạn)
ENV SANDBOX_HOST=0.0.0.0 SANDBOX_PORT=8000 SANDBOX_REQUIRE_ISOLATION=1 PYTHONUNBUFFERED=1
EXPOSE 8000
VOLUME ["/app/logs"]
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status==200 else 1)"
CMD ["python", "-m", "sandbox", "serve"]
