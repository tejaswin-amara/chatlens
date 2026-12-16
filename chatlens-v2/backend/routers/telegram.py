"""Telegram live authentication and sync routes."""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

try:
    from ..celery_worker import save_messages
    from ..parsers.telegram_live import _fetch, check_status, send_code, verify_code
except ImportError:
    from celery_worker import save_messages  # type: ignore[no-redef]
    from parsers.telegram_live import (  # type: ignore[no-redef]
        _fetch,
        check_status,
        send_code,
        verify_code,
    )

logger = logging.getLogger(__name__)
router = APIRouter(tags=["telegram"])


class SendCodeRequest(BaseModel):
    phone: str


class VerifyCodeRequest(BaseModel):
    phone: str
    code: str
    phone_code_hash: str


@router.get("/api/telegram/auth/status")
async def api_telegram_status():
    authorized = await check_status()
    return {"authorized": authorized}


@router.post("/api/telegram/auth/send_code")
async def api_telegram_send_code(req: SendCodeRequest):
    try:
        phone_code_hash = await send_code(req.phone)
        return {"success": True, "phone_code_hash": phone_code_hash}
    except Exception as exc:
        logger.warning("Telegram send_code failed: %s", exc)
        raise HTTPException(
            status_code=400, detail="Unable to send Telegram verification code."
        ) from exc


@router.post("/api/telegram/auth/verify")
async def api_telegram_verify(req: VerifyCodeRequest):
    try:
        success = await verify_code(req.phone, req.code, req.phone_code_hash)
        if success:
            return {"success": True}
        raise HTTPException(status_code=400, detail="Invalid verification code.")
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Telegram verify_code failed: %s", exc)
        raise HTTPException(
            status_code=400, detail="Unable to verify Telegram authentication code."
        ) from exc


@router.post("/api/telegram/auth/sync_live")
async def api_telegram_sync_live():
    try:
        messages = await _fetch(chat_names=None, limit=50)
        await save_messages(messages)
        return {"success": True, "count": len(messages)}
    except Exception as exc:
        logger.warning("Telegram live sync failed: %s", exc)
        raise HTTPException(
            status_code=400, detail="Unable to sync live Telegram messages."
        ) from exc
