# syntax=docker/dockerfile:1

# ── 第一段：构建前端 ────────────────────────────────────────
# 产物不落在 web/src 里，而是单独输出到 /out，最后整目录拷进运行时镜像。
FROM node:22-alpine AS web

WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build -- --outDir /out --emptyOutDir


# ── 第二段：运行时 ──────────────────────────────────────────
FROM python:3.12-slim AS runtime

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH=/app/src

WORKDIR /app

# 先只装依赖：源码改动不会让这一层缓存失效
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --no-dev --no-cache

COPY config ./config
COPY src ./src
COPY --from=web /out ./src/diffguard/web

# 非 root 运行；/app/data 给默认 SQLite 留位置（用 MySQL 时不写这里）
RUN useradd --create-home --uid 10001 app \
    && mkdir -p /app/data \
    && chown -R app:app /app
USER app

EXPOSE 8000

# 容器自己报告存活：探 /health，超时即 unhealthy，compose 依赖它再拉起
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
    CMD python -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).status == 200 else 1)"

# ASGI 服务器：uvicorn 直接跑 FastAPI 应用
CMD ["uvicorn", "diffguard.app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
