"""FastAPI entrypoint assembling ChatLens v2 routers, auth policy, and lifecycle hooks."""

from __future__ import annotations

import logging
import os
import time
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from tenacity import RetryError

try:
    from . import config
    from .database import engine, get_db
    from .diagnostics import diagnostic_buffer
    from .firebase_auth import require_current_user
    from .models import Base
    from .routers.ai import get_analyzer
    from .routers.ai import router as ai_router
    from .routers.chats import get_task_status, message_to_dict
    from .routers.chats import router as chats_router
    from .routers.diagnostics import router as diagnostics_router
    from .routers.spark_bridge import get_spark_status
    from .routers.spark_bridge import router as spark_router
    from .routers.telegram import router as telegram_router
except ImportError:
    from database import engine, get_db  # type: ignore[no-redef]
    from diagnostics import diagnostic_buffer  # type: ignore[no-redef]
    from firebase_auth import require_current_user  # type: ignore[no-redef]
    from models import Base  # type: ignore[no-redef]
    from routers.ai import get_analyzer  # type: ignore[no-redef]
    from routers.ai import router as ai_router  # type: ignore[no-redef]
    from routers.chats import get_task_status, message_to_dict  # type: ignore[no-redef]
    from routers.chats import router as chats_router  # type: ignore[no-redef]
    from routers.diagnostics import router as diagnostics_router  # type: ignore[no-redef]
    from routers.spark_bridge import get_spark_status  # type: ignore[no-redef]
    from routers.spark_bridge import router as spark_router  # type: ignore[no-redef]
    from routers.telegram import router as telegram_router  # type: ignore[no-redef]

    import config  # type: ignore[no-redef]

logger = logging.getLogger(__name__)
MAX_UPLOAD_BYTES = config.MAX_UPLOAD_BYTES
START_TIME = time.time()


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.init_sentry()
    try:
        root_logger = logging.getLogger()
        if diagnostic_buffer not in root_logger.handlers:
            root_logger.addHandler(diagnostic_buffer)
    except Exception as exc:
        logger.debug("Diagnostics logging hook warning: %s", exc)
    try:
        async with engine.begin() as conn:
            if conn.dialect.name == "postgresql":
                await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            await conn.run_sync(Base.metadata.create_all)
    except Exception as exc:
        logger.warning("Database init warning: %s", exc)
    yield
    try:
        await engine.dispose()
    except Exception as exc:
        logger.debug("Engine dispose warning: %s", exc)


app = FastAPI(
    title="ChatLens v2.0 Backend",
    lifespan=lifespan,
    dependencies=[Depends(require_current_user)],
)

cors_origins_env = os.getenv("CORS_ORIGINS")
allowed_origins = (
    [o.strip() for o in cors_origins_env.split(",") if o.strip()]
    if cors_origins_env
    else ["http://localhost:3000", "http://127.0.0.1:3000"]
)
allow_credentials = "*" not in allowed_origins

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=allow_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/healthz")
@app.get("/healthz")
@app.get("/api/health")
async def healthz() -> dict[str, Any]:
    """Health and readiness probe."""
    return {
        "status": "ok",
        "system_status": "ok",
        "timetable": "T05",
        "uptime": time.time() - START_TIME,
        "version": "2.0.0",
    }


@app.get("/api/auth/me")
async def api_auth_me(
    user: dict[str, Any] | None = Depends(require_current_user),
) -> dict[str, Any]:
    """Return the verified identity for the current API caller."""
    return {
        "authenticated": user is not None,
        "email": user.get("email") if user is not None else None,
    }


@app.get("/api/status")
async def status(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """Liveness, readiness, and active database connectivity probe."""
    try:
        await db.execute(text("SELECT 1"))
        db_status = "healthy"
    except Exception:
        logger.exception("Database readiness probe failed")
        db_status = "unhealthy"
    return {
        "status": "ok" if db_status == "healthy" else "degraded",
        "version": "2.0.0",
        "database": db_status,
    }


@app.exception_handler(RetryError)
async def retry_error_handler(request: Request, exc: RetryError):
    return JSONResponse(
        status_code=503, content={"error": "AI provider quota exceeded or service unavailable."}
    )


app.include_router(chats_router)
app.include_router(ai_router)
app.include_router(telegram_router)
app.include_router(spark_router)
app.include_router(diagnostics_router)

__all__ = [
    "MAX_UPLOAD_BYTES",
    "app",
    "get_analyzer",
    "get_spark_status",
    "get_task_status",
    "message_to_dict",
]
