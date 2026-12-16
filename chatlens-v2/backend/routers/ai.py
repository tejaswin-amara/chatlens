"""AI summarization, semantic Q&A, and insights routes."""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import sys
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

try:
    from .. import config
    from ..analyzer import ChatAnalyzer
    from ..core.ai import hybrid_retrieve_messages
    from ..database import get_db
    from ..embeddings import DEFAULT_EMBEDDING_MODEL, generate_embedding
    from ..models import Message
    from .chats import message_to_dict
except ImportError:
    from analyzer import ChatAnalyzer  # type: ignore[no-redef]
    from core.ai import hybrid_retrieve_messages  # type: ignore[no-redef]
    from database import get_db  # type: ignore[no-redef]
    from embeddings import DEFAULT_EMBEDDING_MODEL, generate_embedding  # type: ignore[no-redef]
    from models import Message  # type: ignore[no-redef]

    import config  # type: ignore[no-redef]
    from routers.chats import message_to_dict  # type: ignore[no-redef]

try:
    from google import genai
except ImportError:
    genai = None  # type: ignore

logger = logging.getLogger(__name__)
router = APIRouter(tags=["ai"])

_analyzer: ChatAnalyzer | None = None


def get_analyzer() -> ChatAnalyzer:
    global _analyzer
    if _analyzer is None:
        try:
            _analyzer = ChatAnalyzer()
        except ValueError as exc:
            raise HTTPException(
                status_code=503,
                detail="AI analysis service unavailable: GEMINI_API_KEY is not configured.",
            ) from exc
    return _analyzer


def _resolve_analyzer() -> ChatAnalyzer:
    main_mod = sys.modules.get("main")
    if main_mod is not None and hasattr(main_mod, "get_analyzer"):
        return main_mod.get_analyzer()
    return get_analyzer()


class AskRequest(BaseModel):
    question: str
    chat_name: str | None = None


class ChatRequest(BaseModel):
    chat_name: str


class InsightRequest(BaseModel):
    type: str


@router.get("/api/global_summarize")
async def api_global_summarize(db: Annotated[AsyncSession, Depends(get_db)]):
    result = await db.execute(select(Message).order_by(Message.timestamp.desc()).limit(2000))
    messages = [message_to_dict(msg) for msg in reversed(result.scalars().all())]
    if not messages:
        return {"summary": "No chats have been imported yet. Import a chat to see your summary."}

    summary = await _resolve_analyzer().summarize(messages)
    return {"summary": summary}


@router.post("/api/analyze")
async def api_analyze(req: ChatRequest, db: Annotated[AsyncSession, Depends(get_db)]):
    result = await db.execute(
        select(Message)
        .where(Message.chat_name == req.chat_name)
        .order_by(Message.timestamp.asc())
        .limit(2000)
    )
    messages = [message_to_dict(msg) for msg in result.scalars().all()]
    if not messages:
        raise HTTPException(status_code=404, detail=f"No messages for '{req.chat_name}'.")

    return await _resolve_analyzer().full_analysis(messages)


async def _retrieve_relevant_messages(
    db: Any,
    chat_name: str | None = None,
    query_text: str | None = None,
    query_embedding: list[float] | None = None,
    limit: int = 100,
    expand_window: bool = True,
    window_size: int = 2,
) -> list[Message]:
    """Retrieve relevant messages using Hybrid RRF with fallback to recency."""
    try:
        return await hybrid_retrieve_messages(
            db=db,
            chat_name=chat_name,
            query_text=query_text,
            query_embedding=query_embedding,
            limit=limit,
            window_size=window_size,
            expand_window=expand_window,
        )
    except Exception as exc:
        logger.debug("Hybrid retrieval failed, falling back to basic query: %s", exc)

    query = select(Message)
    if chat_name:
        query = query.where(Message.chat_name == chat_name)
    query = query.order_by(Message.timestamp.asc()).limit(limit)
    exec_res = db.execute(query)
    result = await exec_res if inspect.isawaitable(exec_res) else exec_res
    return list(result.scalars().all())


@router.post("/api/ask")
async def api_ask(req: AskRequest, db: Annotated[AsyncSession, Depends(get_db)]):
    """Answer questions using hybrid semantic retrieval with [M - 2, M + 2] context expansion."""
    safe_question = config.redact_pii(req.question)
    gemini_key = os.getenv("GEMINI_API_KEY") or config.GEMINI_API_KEY
    query_embedding: list[float] | None = None

    if gemini_key and genai is not None:
        try:
            client = config.get_genai_client(gemini_key, genai_mod=genai)
            query_embedding = await asyncio.to_thread(
                generate_embedding,
                client,
                safe_question,
                task_type="RETRIEVAL_QUERY",
                model=DEFAULT_EMBEDDING_MODEL,
            )
        except Exception as exc:
            logger.warning("Query embedding failed during /api/ask: %s", exc)
            query_embedding = None

    messages = await _retrieve_relevant_messages(
        db,
        chat_name=req.chat_name,
        query_text=safe_question,
        query_embedding=query_embedding,
        limit=50,
        expand_window=True,
        window_size=2,
    )

    if not messages:
        return {"answer": "No relevant messages found for that question."}

    context_messages = [message_to_dict(msg) for msg in messages]
    answer = await _resolve_analyzer().ask(safe_question, context_messages)
    return {"answer": answer}


@router.post("/api/chats/{chat_name}/insights")
async def api_chat_insights(
    chat_name: str, req: InsightRequest, db: Annotated[AsyncSession, Depends(get_db)]
):
    result = await db.execute(
        select(Message)
        .where(Message.chat_name == chat_name)
        .order_by(Message.timestamp.asc())
        .limit(2000)
    )
    messages = [message_to_dict(msg) for msg in result.scalars().all()]
    if not messages:
        raise HTTPException(status_code=404, detail=f"No messages for '{chat_name}'.")

    try:
        insight = await _resolve_analyzer().generate_insight(req.type, messages)
        return {"insight": insight}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
