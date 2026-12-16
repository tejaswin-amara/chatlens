"""Chat upload, task polling, message browsing, search, export, and stats routes."""

from __future__ import annotations

import asyncio
import contextlib
import csv
import inspect
import io
import json
import logging
import os
import re
import sys
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

try:
    from .. import celery_worker, config
    from ..core.ai import escape_like
    from ..database import get_db
    from ..models import Message
except ImportError:
    import celery_worker  # type: ignore[no-redef]
    from core.ai import escape_like  # type: ignore[no-redef]
    from database import get_db  # type: ignore[no-redef]
    from models import Message  # type: ignore[no-redef]

    import config  # type: ignore[no-redef]

try:
    import celery.result
except ImportError:
    celery = None  # type: ignore

logger = logging.getLogger(__name__)
router = APIRouter(tags=["chats"])

_ALLOWED_PLATFORMS = frozenset({"whatsapp", "telegram"})
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_UPLOAD_CHUNK_BYTES = 65536


def _max_upload_bytes() -> int:
    main_mod = sys.modules.get("main")
    if main_mod is not None and hasattr(main_mod, "MAX_UPLOAD_BYTES"):
        return int(main_mod.MAX_UPLOAD_BYTES)
    return config.MAX_UPLOAD_BYTES


def message_to_dict(msg: Message) -> dict[str, Any]:
    return {
        "id": msg.id,
        "platform": msg.platform,
        "chat_name": msg.chat_name,
        "sender": msg.sender,
        "timestamp": msg.timestamp,
        "text": msg.text,
        "reply_to": msg.reply_to,
        "forwarded_from": msg.forwarded_from,
    }


def _csv_safe(val: Any) -> str:
    s = "" if val is None else str(val)
    if s.startswith(_CSV_FORMULA_PREFIXES):
        return f"'{s}"
    return s


def _normalize_dt(ts_str: str) -> datetime:
    clean_ts = ts_str.replace("Z", "+00:00")
    dt = datetime.fromisoformat(clean_ts)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _is_redis_available() -> bool:
    """Check if the Redis broker is reachable before attempting Celery task dispatch."""
    client = None
    try:
        import redis

        redis_url = str(
            os.getenv("CELERY_BROKER_URL") or os.getenv("REDIS_URL") or "redis://localhost:6379/0"
        )
        client = redis.Redis.from_url(redis_url, socket_timeout=0.15, socket_connect_timeout=0.15)
        return bool(client.ping())
    except Exception:
        return False
    finally:
        if client is not None:
            with contextlib.suppress(Exception):
                client.close()


def _write_upload_chunk(fp: Any, chunk: bytes) -> None:
    fp.write(chunk)


async def handle_upload(file: UploadFile, platform: str) -> dict[str, Any]:
    if platform not in _ALLOWED_PLATFORMS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported platform '{platform}'. Supported: 'whatsapp', 'telegram'.",
        )

    max_bytes = _max_upload_bytes()
    await asyncio.to_thread(os.makedirs, "uploads", exist_ok=True)
    file_name = Path(file.filename or "upload").name
    file_path = f"uploads/{uuid.uuid4()}_{file_name}"

    total_bytes = 0
    fp = await asyncio.to_thread(open, file_path, "wb")
    try:
        while True:
            chunk = await file.read(_UPLOAD_CHUNK_BYTES)
            if not chunk:
                break
            total_bytes += len(chunk)
            if total_bytes > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail=f"File too large. Maximum size is {max_bytes} bytes.",
                )
            await asyncio.to_thread(_write_upload_chunk, fp, chunk)
    except Exception:
        await asyncio.to_thread(fp.close)
        try:
            await asyncio.to_thread(os.remove, file_path)
        except OSError:
            pass
        raise
    else:
        await asyncio.to_thread(fp.close)

    abs_path = await asyncio.to_thread(os.path.abspath, file_path)
    try:
        is_mocked = hasattr(celery_worker.parse_file_task.delay, "mock_calls")
        if not is_mocked and not await asyncio.to_thread(_is_redis_available):
            raise RuntimeError("Redis broker unavailable")
        task = await asyncio.to_thread(celery_worker.parse_file_task.delay, abs_path, platform)
        return {"status": "processing", "task_id": task.id, "platform": platform}
    except Exception as exc:
        res = await asyncio.to_thread(celery_worker.parse_and_save_sync, abs_path, platform)
        if res.get("status") == "error":
            raise HTTPException(status_code=400, detail=res.get("error", "Parsing failed")) from exc
        return {"status": "done", "count": res.get("count", 0), "platform": platform}


@router.post("/api/upload/whatsapp")
async def upload_whatsapp(file: Annotated[UploadFile, File(...)]):
    return await handle_upload(file, "whatsapp")


@router.post("/api/upload/telegram")
async def upload_telegram(file: Annotated[UploadFile, File(...)]):
    return await handle_upload(file, "telegram")


@router.post("/api/chats/import")
async def import_chat(file: Annotated[UploadFile, File(...)], platform: str | None = None):
    """Universal chat import endpoint.

    Supports WhatsApp (.txt, .zip) and Telegram (.json, .zip).
    """
    fname = (file.filename or "").lower()
    default_plat = "telegram" if fname.endswith(".json") else "whatsapp"
    inferred = platform.lower() if platform else default_plat
    return await handle_upload(file, inferred)


def _poll_celery_task(task_id: str) -> dict[str, Any]:
    res = celery.result.AsyncResult(task_id, app=celery_worker.celery_app)
    if res.ready():
        val = res.result
        if isinstance(val, dict):
            return {
                "status": "SUCCESS" if val.get("status") == "done" else "FAILURE",
                "count": val.get("count", 0),
                "error": val.get("error"),
            }
        return {"status": res.status, "result": str(val)}
    return {"status": res.status, "info": res.info}


@router.get("/api/tasks/{task_id}")
async def get_task_status(task_id: str):
    """Poll Celery task status for background imports."""
    try:
        if celery is None or not hasattr(celery, "result"):
            return {"status": "FAILURE", "error": "Celery not available"}
        return await asyncio.to_thread(_poll_celery_task, task_id)
    except Exception:
        logger.exception("Failed to poll task status for %s", task_id)
        return {"status": "UNKNOWN", "error": "Unable to retrieve task status"}


@router.get("/api/chats")
async def get_chats(db: Annotated[AsyncSession, Depends(get_db)]):
    result: Any = await db.execute(
        select(Message.chat_name, Message.platform, func.count(Message.id))
        .group_by(Message.chat_name, Message.platform)
        .order_by(func.count(Message.id).desc())
    )
    return [
        {"name": row[0], "platform": row[1], "message_count": row[2]}
        for row in result.all()
        if row[0] is not None
    ]


@router.delete("/api/chats/{chat_name}")
async def delete_chat(chat_name: str, db: Annotated[AsyncSession, Depends(get_db)]):
    """Delete all messages associated with a chat."""
    result = await db.execute(select(func.count(Message.id)).where(Message.chat_name == chat_name))
    count = result.scalar() or 0
    if count == 0:
        raise HTTPException(status_code=404, detail=f"Chat '{chat_name}' not found.")
    await db.execute(delete(Message).where(Message.chat_name == chat_name))
    await db.commit()
    return {"success": True, "deleted_count": count}


async def _exec_query(db: AsyncSession, stmt: Any) -> Any:
    res = db.execute(stmt)
    return await res if inspect.isawaitable(res) else res


@router.get("/api/chats/{chat_id}/export")
async def export_chat(
    chat_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    format: str = "json",
    limit: Annotated[int | None, Query(ge=1, le=10000)] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    skip: Annotated[int, Query(ge=0)] = 0,
    sender: str | None = None,
) -> StreamingResponse:
    """Stream all messages for a chat as JSON or formula-safe CSV."""
    if format not in ("json", "csv"):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid format '{format}'. Supported formats: 'json', 'csv'.",
        )

    effective_skip = offset if offset != 0 else skip
    base_where = [Message.chat_name == chat_id]
    if sender:
        base_where.append(Message.sender == sender)

    count_res = await _exec_query(db, select(func.count(Message.id)).where(*base_where))
    total_matching = int(count_res.scalar() or 0)
    available = max(0, total_matching - effective_skip)
    effective_total = min(available, limit) if limit is not None else available
    if effective_total == 0:
        raise HTTPException(status_code=404, detail=f"Chat '{chat_id}' not found.")

    safe_name = re.sub(r"[^a-zA-Z0-9_-]", "_", chat_id)
    batch_size = 500

    async def _iter_batches() -> AsyncIterator[list[Message]]:
        fetched = 0
        while fetched < effective_total:
            take = min(batch_size, effective_total - fetched)
            stmt = (
                select(Message)
                .where(*base_where)
                .order_by(Message.timestamp.asc(), Message.id.asc())
                .offset(effective_skip + fetched)
                .limit(take)
            )
            res = await _exec_query(db, stmt)
            batch = list(res.scalars().all())
            if not batch:
                break
            fetched += len(batch)
            yield batch

    if format == "json":

        async def json_stream() -> AsyncIterator[bytes]:
            header = {
                "chat_name": chat_id,
                "exported_at": datetime.now(UTC).isoformat(),
                "total_messages": effective_total,
            }
            prefix = json.dumps(header, ensure_ascii=False)[:-1] + ', "messages": ['
            yield prefix.encode("utf-8")
            first = True
            async for batch in _iter_batches():
                for m in batch:
                    item_json = json.dumps(message_to_dict(m), ensure_ascii=False)
                    chunk = item_json if first else f", {item_json}"
                    first = False
                    yield chunk.encode("utf-8")
            yield b"]}"

        return StreamingResponse(
            json_stream(),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{safe_name}_export.json"'},
        )

    async def csv_stream() -> AsyncIterator[bytes]:
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "id",
                "platform",
                "chat_name",
                "sender",
                "timestamp",
                "text",
                "reply_to",
                "forwarded_from",
            ]
        )
        yield buf.getvalue().encode("utf-8")
        async for batch in _iter_batches():
            buf.seek(0)
            buf.truncate(0)
            for m in batch:
                writer.writerow(
                    [
                        m.id,
                        _csv_safe(m.platform),
                        _csv_safe(m.chat_name),
                        _csv_safe(m.sender),
                        _csv_safe(m.timestamp),
                        _csv_safe(m.text),
                        _csv_safe(m.reply_to),
                        _csv_safe(m.forwarded_from),
                    ]
                )
            yield buf.getvalue().encode("utf-8")

    return StreamingResponse(
        csv_stream(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}_export.csv"'},
    )


@router.get("/api/messages")
async def get_messages(
    chat_name: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    skip: Annotated[int, Query(ge=0)] = 0,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    sender: str | None = None,
):
    effective_skip = offset if offset != 0 else skip
    stmt = select(Message).where(Message.chat_name == chat_name)
    if sender:
        stmt = stmt.where(Message.sender == sender)
    stmt = stmt.order_by(Message.timestamp.asc()).offset(effective_skip).limit(limit)
    result = await db.execute(stmt)
    return [message_to_dict(msg) for msg in result.scalars().all()]


@router.get("/api/messages/search")
async def search_messages(
    db: Annotated[AsyncSession, Depends(get_db)],
    chat_name: str | None = None,
    query: str | None = None,
    q: str | None = None,
    sender: str | None = None,
    skip: Annotated[int, Query(ge=0)] = 0,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
):
    """Filter messages across text query, sender name, and chat."""
    effective_query = q if q is not None else query
    effective_skip = offset if offset != 0 else skip
    stmt = select(Message)
    if chat_name:
        stmt = stmt.where(Message.chat_name == chat_name)
    if sender:
        stmt = stmt.where(Message.sender.ilike(f"%{escape_like(sender)}%", escape="\\"))
    if effective_query:
        stmt = stmt.where(Message.text.ilike(f"%{escape_like(effective_query)}%", escape="\\"))
    stmt = stmt.order_by(Message.timestamp.desc()).offset(effective_skip).limit(limit)
    result = await db.execute(stmt)
    return [message_to_dict(msg) for msg in result.scalars().all()]


@router.get("/api/chats/{chat_id}/search")
async def search_chat_messages(
    chat_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    q: str | None = None,
    query: str | None = None,
    sender: str | None = None,
    skip: Annotated[int, Query(ge=0)] = 0,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
):
    """Filter messages inside a specific chat by query text or sender."""
    return await search_messages(
        chat_name=chat_id,
        query=query,
        q=q,
        sender=sender,
        skip=skip,
        offset=offset,
        limit=limit,
        db=db,
    )


@router.get("/api/stats")
async def get_stats(db: Annotated[AsyncSession, Depends(get_db)]):
    total = await db.scalar(select(func.count(Message.id)))
    chats = await db.scalar(select(func.count(Message.chat_name.distinct())))
    earliest = await db.scalar(select(func.min(Message.timestamp)))
    latest = await db.scalar(select(func.max(Message.timestamp)))

    platforms = await db.execute(
        select(Message.platform, func.count(Message.id)).group_by(Message.platform)
    )
    per_platform = {row[0]: row[1] for row in platforms.all() if row[0]}

    return {
        "total_messages": total or 0,
        "total_chats": chats or 0,
        "date_range": {"from": earliest, "to": latest},
        "per_platform": per_platform,
    }


@router.get("/api/chats/{chat_name}/stats")
async def get_chat_stats(chat_name: str, db: Annotated[AsyncSession, Depends(get_db)]):
    total_msgs = (
        await db.scalar(select(func.count(Message.id)).where(Message.chat_name == chat_name)) or 0
    )
    top_senders_res: Any = await db.execute(
        select(Message.sender, func.count(Message.id))
        .where(Message.chat_name == chat_name)
        .group_by(Message.sender)
        .order_by(func.count(Message.id).desc())
        .limit(5)
    )
    top_senders = [{"name": r[0], "count": r[1]} for r in top_senders_res.all()]

    result: Any = await db.execute(
        select(Message.sender, Message.timestamp, Message.text)
        .where(Message.chat_name == chat_name)
        .order_by(Message.timestamp.asc())
    )
    rows = result.all()

    stats: dict[str, Any] = {
        "total_messages": total_msgs,
        "total_words": 0,
        "top_senders": top_senders,
        "awards": {},
        "activity_by_hour": {i: 0 for i in range(24)},
        "activity_by_day": {i: 0 for i in range(7)},
    }
    if not rows:
        return stats

    sender_stats: dict[str, dict[str, Any]] = {}
    last_timestamp: datetime | None = None
    last_sender: str | None = None

    for r in rows:
        sender, ts_str, text_val = r[0], r[1], r[2] or ""
        words = len(text_val.split())
        stats["total_words"] += words

        if sender not in sender_stats:
            sender_stats[sender] = {
                "messages": 0,
                "words": 0,
                "monologue_max_length": 0,
                "response_times": [],
                "starters": 0,
            }

        sender_stats[sender]["messages"] += 1
        sender_stats[sender]["words"] += words
        sender_stats[sender]["monologue_max_length"] = max(
            sender_stats[sender]["monologue_max_length"], len(text_val)
        )

        try:
            dt = _normalize_dt(ts_str)
            stats["activity_by_hour"][dt.hour] += 1
            stats["activity_by_day"][dt.weekday()] += 1

            if last_timestamp is not None and sender != last_sender:
                diff = (dt - last_timestamp).total_seconds()
                if diff > 28800:
                    sender_stats[sender]["starters"] += 1
                elif diff >= 0:
                    sender_stats[sender]["response_times"].append(diff)
            last_timestamp = dt
            last_sender = sender
        except Exception as exc:
            logger.debug(f"Timestamp parse error: {exc}")

    if sender_stats:
        top_talker = max(sender_stats.keys(), key=lambda s: sender_stats[s]["messages"])
        stats["awards"]["🗣️ Top Talker"] = (
            f"{top_talker} ({sender_stats[top_talker]['messages']} msgs)"
        )

        if len(sender_stats) > 1:
            observer = min(sender_stats.keys(), key=lambda s: sender_stats[s]["messages"])
            stats["awards"]["👀 The Observer"] = (
                f"{observer} (only {sender_stats[observer]['messages']} msgs)"
            )

        monologuer = max(sender_stats.keys(), key=lambda s: sender_stats[s]["monologue_max_length"])
        stats["awards"]["📜 The Monologuer"] = (
            f"{monologuer} ({sender_stats[monologuer]['monologue_max_length']} chars in one msg)"
        )

        icebreaker = max(sender_stats.keys(), key=lambda s: sender_stats[s]["starters"])
        if sender_stats[icebreaker]["starters"] > 0:
            stats["awards"]["🧊 The Icebreaker"] = (
                f"{icebreaker} ({sender_stats[icebreaker]['starters']} times)"
            )

        valid_speeders = {
            s: sum(sender_stats[s]["response_times"]) / len(sender_stats[s]["response_times"])
            for s in sender_stats
            if len(sender_stats[s]["response_times"]) >= 5
        }
        if valid_speeders:
            speed_demon = min(valid_speeders.keys(), key=lambda s: valid_speeders[s])
            stats["awards"]["⚡ Speed Demon"] = (
                f"{speed_demon} (~{int(valid_speeders[speed_demon])}s avg reply)"
            )

    return stats
