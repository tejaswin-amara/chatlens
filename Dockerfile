# Multi-stage production Dockerfile for SPARK PA Daemon
# Target Runtime: Python 3.12-slim + uv
# Timezone: Asia/Kolkata (IST)

FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b AS builder

# Install uv binary from official image (pinned by multi-arch digest)
COPY --from=ghcr.io/astral-sh/uv:0.5.21@sha256:87d729f94c87d0aade077260d07d899848f027b7ef37e734dca711c7ceffd3cf /uv /uvx /bin/

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1

WORKDIR /app

# Cache dependencies (including local ONNX OCR stack)
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --extra ocr --no-install-project

# Runtime stage
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH" \
    TZ="Asia/Kolkata" \
    PORT=7860 \
    SPARK_DB="/tmp/spark.db" \
    ENABLE_HEALTH_SERVER="true"

WORKDIR /app

# Create unprivileged user (UID 10001)
RUN groupadd -g 10001 appgroup && \
    useradd -u 10001 -g appgroup -s /bin/false -m appuser

# Copy virtual environment from builder
COPY --from=builder /app/.venv /app/.venv

# Copy application source and data
COPY --chown=appuser:appgroup src /app/src
COPY --chown=appuser:appgroup data /app/data
COPY --chown=appuser:appgroup pyproject.toml /app/

# Ensure workspace writable for SQLite WAL mode
RUN chown -R appuser:appgroup /app

USER appuser

EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=45s --retries=3 \
  CMD python -c "import os, urllib.request; port = os.getenv('PORT', '7860'); urllib.request.urlopen(f'http://127.0.0.1:{port}/healthz', timeout=4)" || exit 1

CMD ["python", "-m", "src.main"]
