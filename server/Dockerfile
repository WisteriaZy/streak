FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

COPY pyproject.toml uv.lock* ./
RUN uv sync --no-dev --no-install-project

COPY app ./app
RUN uv sync --no-dev

RUN mkdir -p /data/backups

ENV DATA_DIR=/data \
    PORT=8016 \
    MCP_PORT=8017

EXPOSE 8016 8017

CMD ["uv", "run", "--no-sync", "python", "-m", "app.main"]
