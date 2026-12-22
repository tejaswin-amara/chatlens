"""SPARK SQLite/TOML standalone bridge routes (decoupled from src.*)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import sqlite3
import time
import tomllib
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

try:
    from .. import config
    from ..database import get_db
    from ..firebase_auth import require_current_user
    from ..models import Message
except ImportError:
    from database import get_db  # type: ignore[no-redef]
    from firebase_auth import require_current_user  # type: ignore[no-redef]
    from models import Message  # type: ignore[no-redef]

    import config  # type: ignore[no-redef]

try:
    from google import genai
except ImportError:
    genai = None  # type: ignore

logger = logging.getLogger(__name__)
router = APIRouter(tags=["spark"])

_COURSE_INFO: dict[str, tuple[str, str]] = {
    "DLAC": ("25CS3112E", "Deep Learning With Accelerated Computing"),
    "CIS": ("25CS2206E", "Cloud Infrastructure And Services"),
    "CNNP": ("25CS2208E", "Computer Networks And Network Programming"),
    "GENAI": ("25CS2207E", "Generative Ai And Ai Platform Engineering"),
    "GLBC": ("25UC0037", "Global Logic Building Contest Practicum"),
    "SDG": ("25UC0032E", "Insights to Sustainable Development Goals"),
    "ISDG": ("25UC0032E", "Insights to Sustainable Development Goals"),
    "KABADDI": ("25SP2108E", "Kabaddi"),
    "KABBADI": ("25SP2108E", "Kabaddi"),
}

_PERIOD_TIMES: dict[int, tuple[str, str, int, int, int, int]] = {
    1: ("08:10 AM", "09:00 AM", 8, 10, 9, 0),
    2: ("09:00 AM", "09:50 AM", 9, 0, 9, 50),
    3: ("10:00 AM", "10:50 AM", 10, 0, 10, 50),
    4: ("10:50 AM", "11:40 AM", 10, 50, 11, 40),
    5: ("11:50 AM", "12:40 PM", 11, 50, 12, 40),
    7: ("01:20 PM", "02:10 PM", 13, 20, 14, 10),
    8: ("02:20 PM", "03:10 PM", 14, 20, 15, 10),
    9: ("03:10 PM", "04:00 PM", 15, 10, 16, 0),
    10: ("04:10 PM", "05:00 PM", 16, 10, 17, 0),
    11: ("05:00 PM", "05:50 PM", 17, 0, 17, 50),
    12: ("06:00 PM", "06:50 PM", 18, 0, 18, 50),
    13: ("06:50 PM", "07:40 PM", 18, 50, 19, 40),
}


class TimetableOverrideRequest(BaseModel):
    target_date: str | None = None
    period: int | None = None
    course_code: str
    course_name: str | None = None
    room: str | None = None
    status: str = "OVERRIDE"
    summary: str = ""


class SayDeadlinesRequest(BaseModel):
    query: str | None = None


def _resolve_data_file(env_name: str, default_rel: str) -> Path | None:
    raw = os.getenv(env_name) or default_rel
    p = Path(raw)
    if p.exists():
        return p
    if not p.is_absolute():
        repo_root = Path(__file__).resolve().parents[3]
        alt = repo_root / raw
        if alt.exists():
            return alt
    return None


def _load_timetable_toml_sync() -> dict[str, Any] | None:
    path = _resolve_data_file("SPARK_TIMETABLE", "data/timetable_T05.toml")
    if path is None:
        return None
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
        return data if isinstance(data, dict) else None
    except Exception as exc:
        logger.debug("Failed to load timetable TOML: %s", exc)
        return None


def _load_calendar_milestones_sync() -> list[tuple[str, str, date]]:
    path = _resolve_data_file("SPARK_CALENDAR", "data/academic_calendar_2026_27.toml")
    if path is None:
        return []
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except Exception as exc:
        logger.debug("Failed to load calendar TOML: %s", exc)
        return []

    milestones: list[tuple[str, str, date]] = []
    if not isinstance(data, dict):
        return milestones
    skip_keys = {"term", "name", "start", "end", "classwork_start", "events"}
    for term_name, term_data in data.items():
        if not isinstance(term_data, dict):
            continue
        for k, v in term_data.items():
            if k in skip_keys:
                continue
            if isinstance(v, date) and not isinstance(v, datetime):
                milestones.append((term_name, k, v))
            elif isinstance(v, str):
                try:
                    milestones.append((term_name, k, date.fromisoformat(v)))
                except ValueError:
                    pass
    return milestones


def _read_spark_status_sync() -> dict[str, Any]:
    db_path = config.resolve_spark_db_path()
    if not os.path.exists(db_path):
        return {
            "status": "offline",
            "message": "SPARK PA database not found. Daemon has not been started yet.",
            "mode": os.getenv("SPARK_MODE", "dry"),
            "seen_messages": 0,
            "pending": [],
            "writes": [],
        }

    try:
        conn = config.spark_connect(db_path, readonly=True)
        cur = conn.cursor()

        pending_rows = []
        for query_sql in (
            "SELECT id, created, status, event_json FROM pending ORDER BY id DESC LIMIT 10;",
            "SELECT id, ts, status, event_json FROM pending ORDER BY id DESC LIMIT 10;",
        ):
            try:
                cur.execute(query_sql)
                for r in cur.fetchall():
                    pending_rows.append({"id": r[0], "ts": r[1], "status": r[2], "event": r[3]})
                break
            except sqlite3.OperationalError:
                continue

        writes_rows = []
        try:
            cur.execute(
                "SELECT id, ts, kind, event_id, undone FROM writes ORDER BY id DESC LIMIT 10;"
            )
            for r in cur.fetchall():
                writes_rows.append(
                    {"id": r[0], "ts": r[1], "kind": r[2], "event_id": r[3], "undone": bool(r[4])}
                )
        except sqlite3.OperationalError:
            pass

        seen_count = 0
        try:
            cur.execute("SELECT COUNT(*) FROM seen;")
            row = cur.fetchone()
            seen_count = int(row[0]) if row else 0
        except sqlite3.OperationalError:
            pass

        conn.close()
        return {
            "status": "online",
            "mode": os.getenv("SPARK_MODE", "dry"),
            "seen_messages": seen_count,
            "pending": pending_rows,
            "writes": writes_rows,
        }
    except Exception as exc:
        logger.warning("Failed to read SPARK status: %s", exc)
        return {"status": "error", "error": "Unable to read SPARK database"}


def _read_overrides_for_date_sync(target_date: str) -> list[dict[str, Any]]:
    db_path = config.resolve_spark_db_path()
    if not os.path.exists(db_path):
        return []
    try:
        conn = config.spark_connect(db_path, readonly=True)
        cur = conn.cursor()
        cur.execute(
            "SELECT period, course_code, course_name, room, status, summary "
            "FROM timetable_overrides WHERE target_date = ? ORDER BY period ASC;",
            (target_date,),
        )
        rows = [
            {
                "period": r[0],
                "course_code": r[1],
                "course_name": r[2],
                "room": r[3],
                "status": r[4],
                "summary": r[5],
            }
            for r in cur.fetchall()
        ]
        conn.close()
        return rows
    except Exception as exc:
        logger.debug("Overrides query skipped: %s", exc)
        return []


def _record_override_sync(
    target_date: str,
    period: int | None,
    course_code: str,
    course_name: str | None,
    room: str | None,
    status: str,
    summary: str,
) -> int:
    db_path = config.resolve_spark_db_path()
    if not os.path.exists(db_path):
        raise FileNotFoundError("SPARK database not found")
    conn = config.spark_connect(db_path, readonly=False)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS timetable_overrides (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                target_date TEXT NOT NULL,
                period INTEGER,
                course_code TEXT NOT NULL,
                course_name TEXT,
                room TEXT,
                status TEXT NOT NULL,
                summary TEXT,
                created REAL
            );
            """
        )
        cur = conn.execute(
            "INSERT INTO timetable_overrides "
            "(target_date, period, course_code, course_name, room, status, summary, created) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?);",
            (target_date, period, course_code, course_name, room, status, summary, time.time()),
        )
        conn.commit()
        return int(cur.lastrowid or 0)
    finally:
        conn.close()


def _read_pending_and_outbox_sync() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    db_path = config.resolve_spark_db_path()
    if not os.path.exists(db_path):
        return [], []
    pending_rows: list[dict[str, Any]] = []
    outbox_rows: list[dict[str, Any]] = []
    try:
        conn = config.spark_connect(db_path, readonly=True)
        cur = conn.cursor()
        try:
            cur.execute(
                "SELECT id, created, status, event_json FROM pending "
                "WHERE status = 'PENDING' ORDER BY id DESC LIMIT 20;"
            )
            for r in cur.fetchall():
                ev_data: dict[str, Any] = {}
                if r[3]:
                    try:
                        ev_data = json.loads(r[3])
                    except Exception:
                        ev_data = {}
                pending_rows.append(
                    {
                        "id": r[0],
                        "created": r[1],
                        "status": r[2],
                        "event": ev_data.get("event", ev_data) if isinstance(ev_data, dict) else {},
                    }
                )
        except sqlite3.OperationalError:
            pass

        try:
            cur.execute(
                "SELECT id, ts, event_type, payload_json, processed FROM chatlens_outbox "
                "ORDER BY id DESC LIMIT 50;"
            )
            for r in cur.fetchall():
                p_data: dict[str, Any] = {}
                if r[3]:
                    try:
                        p_data = json.loads(r[3])
                    except Exception:
                        p_data = {}
                outbox_rows.append(
                    {
                        "id": r[0],
                        "ts": r[1],
                        "event_type": r[2],
                        "payload": p_data if isinstance(p_data, dict) else {},
                        "processed": r[4],
                    }
                )
        except sqlite3.OperationalError:
            pass

        conn.close()
    except Exception as exc:
        logger.debug("SPARK pending/outbox query failed: %s", exc)
    return pending_rows, outbox_rows


def _read_meta_keys_sync(*keys: str) -> str | None:
    db_path = config.resolve_spark_db_path()
    if not os.path.exists(db_path):
        return None
    try:
        conn = config.spark_connect(db_path, readonly=True)
        cur = conn.cursor()
        for key in keys:
            cur.execute("SELECT value FROM meta WHERE key = ?;", (key,))
            row = cur.fetchone()
            if row and row[0]:
                conn.close()
                return str(row[0])
        conn.close()
    except Exception as exc:
        logger.debug("Meta lookup failed: %s", exc)
    return None


def _build_effective_today_slots(
    today: date,
    tt_data: dict[str, Any] | None,
    overrides: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    day_abbr = today.strftime("%a")
    base_slots: list[dict[str, Any]] = []
    if tt_data:
        for s in tt_data.get("slot", []):
            if str(s.get("day", "")).lower() == day_abbr.lower():
                base_slots.append(
                    {
                        "period": int(s.get("period", 0)),
                        "course": str(s.get("course", "")),
                        "room": str(s.get("room", "")),
                        "faculty": str(s.get("faculty", "")),
                        "override": None,
                        "status": "NORMAL",
                    }
                )

    override_by_period = {ov["period"]: ov for ov in overrides if ov.get("period") is not None}
    for slot in base_slots:
        ov = override_by_period.pop(slot["period"], None)
        if ov:
            if ov["status"] == "CANCELLED":
                slot["override"] = "CANCELLED"
                slot["status"] = "CANCELLED"
            else:
                slot["room"] = ov["room"] or slot["room"]
                slot["override"] = ov["summary"] or f"Room changed to {slot['room']}"
                slot["status"] = "OVERRIDE"

    for ov in override_by_period.values():
        base_slots.append(
            {
                "period": ov["period"] or 0,
                "course": ov["course_name"] or ov["course_code"],
                "room": ov["room"] or "",
                "faculty": "",
                "override": ov["summary"] or ov["status"],
                "status": "CANCELLED" if ov["status"] == "CANCELLED" else "OVERRIDE",
            }
        )

    base_slots.sort(key=lambda x: x["period"])
    return base_slots


@router.get("/api/spark/status")
async def get_spark_status():
    """Read-only status bridge inspecting SPARK PA SQLite database (spark.db)."""
    return await asyncio.to_thread(_read_spark_status_sync)


@router.get("/api/timetable/today")
async def api_timetable_today(
    user: Annotated[dict[str, Any] | None, Depends(require_current_user)],
):
    """Retrieve today's effective class timetable with real-time room overrides."""
    today = config.today_ist()
    tt_data = await asyncio.to_thread(_load_timetable_toml_sync)
    overrides = await asyncio.to_thread(_read_overrides_for_date_sync, today.isoformat())
    slots_data = _build_effective_today_slots(today, tt_data, overrides)
    if tt_data is None and not slots_data:
        return {"date": today.isoformat(), "slots": [], "message": "No timetable loaded"}
    return {
        "date": today.isoformat(),
        "day": today.strftime("%A"),
        "slots": slots_data,
    }


@router.get("/api/timetable/week")
async def api_timetable_week(
    user: Annotated[dict[str, Any] | None, Depends(require_current_user)],
):
    """Retrieve all slots for the full weekly timetable."""
    tt_data = await asyncio.to_thread(_load_timetable_toml_sync)
    if not tt_data:
        return {"slots": []}
    meta = tt_data.get("meta", {})
    return {
        "meta": {
            "term": meta.get("term", "T05"),
            "valid_from": str(meta.get("valid_from", "")),
            "valid_to": str(meta.get("valid_to", "")),
        },
        "slots": [
            {
                "day": s.get("day", ""),
                "period": s.get("period", 0),
                "course": s.get("course", ""),
                "room": s.get("room", ""),
                "faculty": s.get("faculty", ""),
            }
            for s in tt_data.get("slot", [])
        ],
    }


@router.post("/api/timetable/override")
async def api_timetable_override(
    req: TimetableOverrideRequest,
    user: Annotated[dict[str, Any] | None, Depends(require_current_user)],
):
    """Persist a room override or class cancellation into SPARK SQLite."""
    target_date = req.target_date or config.today_ist().strftime("%Y-%m-%d")
    status_norm = req.status.upper()
    summary = (
        req.summary
        or f"Manual override via ChatLens web: {req.course_code} -> {req.room or status_norm}"
    )
    try:
        row_id = await asyncio.to_thread(
            _record_override_sync,
            target_date,
            req.period,
            req.course_code,
            req.course_name,
            req.room,
            status_norm,
            summary,
        )
        return {
            "success": True,
            "id": row_id,
            "target_date": target_date,
            "course_code": req.course_code,
            "status": status_norm,
            "room": req.room,
        }
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=503,
            detail="SPARK database is unavailable; timetable override could not be persisted.",
        ) from exc
    except sqlite3.OperationalError as exc:
        logger.warning("SPARK database write failed during timetable override: %s", exc)
        raise HTTPException(
            status_code=503,
            detail="SPARK database is read-only or busy; timetable override could not be saved.",
        ) from exc
    except Exception as exc:
        logger.exception("Unexpected timetable override failure")
        raise HTTPException(
            status_code=503,
            detail="Unable to persist timetable override.",
        ) from exc


@router.get("/api/deadlines")
async def api_deadlines(user: Annotated[dict[str, Any] | None, Depends(require_current_user)]):
    """Retrieve upcoming academic calendar milestones and pending tasks."""
    today = config.today_ist()
    raw_milestones = await asyncio.to_thread(_load_calendar_milestones_sync)
    milestones = [
        {
            "title": m_name,
            "date": m_date.isoformat(),
            "term": term,
            "days_remaining": (m_date - today).days,
        }
        for term, m_name, m_date in raw_milestones
        if m_date >= today
    ]
    milestones.sort(key=lambda x: str(x["date"]))

    pending_list, _ = await asyncio.to_thread(_read_pending_and_outbox_sync)
    formatted_tasks = []
    for p in pending_list:
        ev = p.get("event", {})
        formatted_tasks.append(
            {
                "id": p.get("id"),
                "summary": ev.get("summary") or ev.get("description") or "Task / Assignment",
                "status": p.get("status"),
                "created": p.get("created"),
            }
        )

    return {
        "today": today.isoformat(),
        "milestones": milestones[:10],
        "tasks": formatted_tasks,
    }


@router.post("/api/deadlines/say")
async def api_deadlines_say(
    user: Annotated[dict[str, Any] | None, Depends(require_current_user)],
    req: SayDeadlinesRequest | None = None,
):
    """Use Gemini AI to synthesize a voice-ready audio briefing script."""
    today = config.today_ist()
    tt_data = await asyncio.to_thread(_load_timetable_toml_sync)
    overrides = await asyncio.to_thread(_read_overrides_for_date_sync, today.isoformat())
    effective_today = _build_effective_today_slots(today, tt_data, overrides)
    raw_milestones = await asyncio.to_thread(_load_calendar_milestones_sync)

    schedule_summary = (
        ", ".join(
            f"Period {s['period']}: {s['course']} in {s['room']} ({s['override'] or 'Normal'})"
            for s in effective_today
        )
        or "No scheduled classes today."
    )

    upcoming = sorted(
        (m_date, f"{m_name} on {m_date.strftime('%d %B %Y')}")
        for _, m_name, m_date in raw_milestones
        if m_date >= today
    )
    milestone_str = "; ".join(label for _, label in upcoming[:5])

    api_key = os.getenv("GEMINI_API_KEY") or config.GEMINI_API_KEY
    if not api_key or genai is None:
        return {
            "script": (
                f"Good day! Today you have: {schedule_summary}. "
                f"Upcoming milestones: {milestone_str or 'None'}. "
                "Make sure to stay ahead on your courses!"
            )
        }

    owner_name = os.getenv("SPARK_OWNER_NAME") or "the student"
    default_query = "Give me my full briefing and say the deadlines"
    user_query = config.redact_pii(req.query if req and req.query else default_query)
    prompt = (
        f"You are the personal AI executive assistant for {owner_name}.\n"
        f"Today is {today.strftime('%A, %d %B %Y')}.\n"
        f"Today's schedule: {schedule_summary}\n"
        f"Upcoming academic milestones: {milestone_str or 'None registered'}\n\n"
        f"User request: {user_query}.\n\n"
        "Provide a natural, energetic, spoken-style briefing script that covers "
        "today's classes, room changes, and important approaching deadlines "
        "in 3-4 spoken sentences."
    )

    try:
        client = config.get_genai_client(api_key, genai_mod=genai)
        model_name = os.getenv("GEMINI_MODEL") or config.GEMINI_MODEL
        response = await asyncio.to_thread(
            client.models.generate_content,
            model=model_name,
            contents=prompt,
        )
        return {"script": response.text or ""}
    except Exception as exc:
        logger.warning("Error generating voice briefing: %s", exc)
        return {"script": "Unable to generate AI briefing at this moment."}


@router.get("/api/academic/ribbon")
async def api_academic_ribbon(
    user: Annotated[dict[str, Any] | None, Depends(require_current_user)],
) -> dict[str, Any]:
    """Retrieve unified academic ribbon payload: next class, today's schedule, and deadlines."""
    now = config.now_ist()
    today = now.date()

    tt_data = await asyncio.to_thread(_load_timetable_toml_sync)
    overrides = await asyncio.to_thread(_read_overrides_for_date_sync, today.isoformat())
    effective_slots = _build_effective_today_slots(today, tt_data, overrides)

    today_schedule: list[dict[str, Any]] = []
    next_class: dict[str, Any] | None = None

    for s in effective_slots:
        p = int(s.get("period", 0))
        c_name = str(s.get("course", ""))
        code_and_name = _COURSE_INFO.get(c_name.upper(), ("", c_name))
        c_code = code_and_name[0]
        display_name = code_and_name[1] or c_name
        room = str(s.get("room", ""))
        faculty = str(s.get("faculty", ""))
        override = s.get("override")

        start_str, end_str = "", ""
        status = "CANCELLED" if override == "CANCELLED" else "UPCOMING"
        start_dt = None
        end_dt = None

        if p in _PERIOD_TIMES:
            p_t = _PERIOD_TIMES[p]
            start_str, end_str = p_t[0], p_t[1]
            start_dt = now.replace(hour=p_t[2], minute=p_t[3], second=0, microsecond=0)
            end_dt = now.replace(hour=p_t[4], minute=p_t[5], second=0, microsecond=0)

            if override == "CANCELLED":
                status = "CANCELLED"
            elif now < start_dt:
                status = "UPCOMING"
            elif start_dt <= now <= end_dt:
                status = "IN_PROGRESS"
            else:
                status = "COMPLETED"

        today_schedule.append(
            {
                "period": p,
                "course": display_name,
                "course_code": c_code,
                "room": room,
                "faculty": faculty,
                "start_time": start_str,
                "end_time": end_str,
                "override": override,
                "status": status,
            }
        )

        if next_class is None and status in ("IN_PROGRESS", "UPCOMING"):
            if status == "IN_PROGRESS" and end_dt:
                mins_left = max(0, int((end_dt - now).total_seconds() / 60))
                time_rem_str = f"in progress ({mins_left}m remaining)"
                mins_to_start = 0
            elif start_dt:
                mins_to_start = max(0, int((start_dt - now).total_seconds() / 60))
                hrs, rem_m = divmod(mins_to_start, 60)
                time_rem_str = f"in {hrs}h {rem_m}m" if hrs > 0 else f"in {rem_m}m"
            else:
                mins_to_start = 0
                time_rem_str = "upcoming"

            next_class = {
                "course": display_name,
                "course_code": c_code,
                "room": room,
                "period": p,
                "faculty": faculty,
                "start_time": start_str,
                "end_time": end_str,
                "status": status,
                "minutes_until_start": mins_to_start,
                "time_remaining_str": time_rem_str,
            }

    pending_list, outbox_events = await asyncio.to_thread(_read_pending_and_outbox_sync)
    approaching_deadlines: list[dict[str, Any]] = []
    seen_deadlines: set[str] = set()

    def _add_deadline(
        item_id: Any,
        title: str,
        course: str,
        target_date_str: Any,
        is_exam: bool,
        source: str,
    ) -> None:
        d_key = f"{title}_{target_date_str}"
        if d_key in seen_deadlines:
            return
        seen_deadlines.add(d_key)
        days_remaining = None
        if target_date_str:
            with contextlib.suppress(Exception):
                t_date = datetime.strptime(str(target_date_str)[:10], "%Y-%m-%d").date()
                days_remaining = (t_date - today).days
        approaching_deadlines.append(
            {
                "id": item_id,
                "title": title,
                "course": course,
                "target_date": str(target_date_str) if target_date_str else None,
                "days_remaining": days_remaining,
                "type": "exam" if is_exam else "task",
                "source": source,
            }
        )

    for ob in outbox_events:
        ev_type = str(ob.get("event_type", ""))
        payload = ob.get("payload", {})
        intent = str(payload.get("intent", "")).upper()
        if "deadline" in ev_type.lower() or intent in ("TASK_DEADLINE", "EXAM_DEADLINE"):
            _add_deadline(
                ob.get("id"),
                str(payload.get("summary") or payload.get("text") or "Academic Deadline"),
                str(payload.get("course_name") or payload.get("course_code") or ""),
                payload.get("target_date"),
                "exam" in ev_type.lower() or intent == "EXAM_DEADLINE",
                "outbox",
            )

    for p_item in pending_list:
        ev = p_item.get("event", {})
        intent = str(ev.get("intent", "")).upper()
        if (
            intent in ("TASK_DEADLINE", "EXAM_DEADLINE")
            or "deadline" in str(ev.get("summary", "")).lower()
        ):
            _add_deadline(
                p_item.get("id"),
                str(ev.get("summary") or ev.get("description") or "Pending Task"),
                str(ev.get("course_name") or ev.get("course_code") or ""),
                ev.get("target_date"),
                intent == "EXAM_DEADLINE",
                "pending",
            )

    raw_milestones = await asyncio.to_thread(_load_calendar_milestones_sync)
    for term, m_name, m_date in raw_milestones:
        if m_date >= today:
            days_rem = (m_date - today).days
            if days_rem <= 30:
                approaching_deadlines.append(
                    {
                        "id": f"milestone_{term}_{m_name}",
                        "title": m_name,
                        "course": term,
                        "target_date": m_date.isoformat(),
                        "days_remaining": days_rem,
                        "type": "milestone",
                        "source": "calendar",
                    }
                )

    def _deadline_sort_key(d: dict[str, Any]) -> tuple[int, int]:
        dr = d.get("days_remaining")
        if dr is None:
            return (1, 9999)
        if dr < 0:
            return (2, dr)
        return (0, dr)

    approaching_deadlines.sort(key=_deadline_sort_key)

    return {
        "status": "ok",
        "today": today.isoformat(),
        "now": now.isoformat(),
        "next_class": next_class,
        "today_schedule": today_schedule,
        "approaching_deadlines": approaching_deadlines[:10],
    }


@router.get("/api/erp/attendance/bunk-simulation")
async def api_erp_bunk_simulation(
    course: str,
    user: Annotated[dict[str, Any] | None, Depends(require_current_user)],
    skip: int = 1,
) -> dict[str, Any]:
    """Simulate projected attendance and safe bunk capacity when skipping classes."""
    if skip < 0:
        raise HTTPException(status_code=400, detail="Skip count must be non-negative.")

    cached_raw = await asyncio.to_thread(_read_meta_keys_sync, "erp_attendance_cache")
    if not cached_raw:
        raise HTTPException(
            status_code=404,
            detail="No cached ERP attendance records found. Please trigger an ERP sync first.",
        )

    try:
        records = json.loads(cached_raw)
    except Exception as exc:
        logger.warning("Failed to decode ERP attendance cache: %s", exc)
        raise HTTPException(
            status_code=500, detail="Failed to decode cached ERP attendance records."
        ) from exc

    if not isinstance(records, list) or not records:
        raise HTTPException(status_code=404, detail="Attendance cache is empty.")

    q = course.strip().lower()
    matched_record: dict[str, Any] | None = None
    for r in records:
        c_code = str(r.get("course_code") or r.get("code") or r.get("course_id") or "").lower()
        c_name = str(r.get("course_name") or r.get("course_desc") or r.get("name") or "").lower()
        if q == c_code or q == c_name or q in c_code or q in c_name:
            matched_record = r
            break

    if not matched_record:
        raise HTTPException(
            status_code=404,
            detail=f"Course '{course}' not found in cached attendance records.",
        )

    course_identifier = (
        matched_record.get("course_code")
        or matched_record.get("code")
        or matched_record.get("course_id")
        or course
    )
    course_title = (
        matched_record.get("course_name")
        or matched_record.get("course_desc")
        or matched_record.get("name")
        or ""
    )

    try:
        conducted = int(float(matched_record.get("conducted") or 0))
    except (ValueError, TypeError):
        conducted = 0
    try:
        attended = int(float(matched_record.get("attended") or 0))
    except (ValueError, TypeError):
        attended = 0

    current_pct = (
        round((attended / conducted) * 100.0, 2)
        if conducted > 0
        else float(matched_record.get("percentage") or 0.0)
    )

    if "safe_bunks" in matched_record:
        current_bunks = int(matched_record["safe_bunks"])
    elif conducted > 0:
        current_bunks = max(0, math.floor((100 * attended - 85 * conducted) / 85))
    else:
        current_bunks = 0

    projected_conducted = conducted + skip
    if projected_conducted > 0:
        projected_pct = round((attended / projected_conducted) * 100.0, 2)
        projected_bunks = max(0, math.floor((100 * attended - 85 * projected_conducted) / 85))
    else:
        projected_pct = current_pct
        projected_bunks = current_bunks

    if projected_pct >= 85.0:
        status = "SAFE"
        warning = None
    elif projected_pct >= 75.0:
        status = "WARNING"
        warning = f"Attendance drops to {projected_pct}%, falling below the 85% target buffer."
    else:
        status = "CRITICAL"
        recovery_needed = max(0, math.ceil((75 * projected_conducted - 100 * attended) / 25))
        warning = (
            f"Attendance drops to {projected_pct}%, breaching the 75% detention threshold! "
            f"Must attend {recovery_needed} consecutive classes to recover."
        )

    return {
        "course": course_identifier,
        "course_name": course_title,
        "current_pct": current_pct,
        "projected_pct": projected_pct,
        "current_bunks": current_bunks,
        "projected_bunks": projected_bunks,
        "status": status,
        "warning": warning,
        "attended": attended,
        "conducted": conducted,
        "projected_conducted": projected_conducted,
        "skip": skip,
    }


@router.get("/api/erp/hall-ticket")
async def api_erp_hall_ticket(
    user: Annotated[dict[str, Any] | None, Depends(require_current_user)],
) -> dict[str, Any]:
    """Retrieve parsed hall ticket exam schedule and seat allocation from SPARK cache."""
    raw = await asyncio.to_thread(
        _read_meta_keys_sync, "erp_hall_ticket_cache", "erp_exam_seating_cache"
    )
    cached_data: Any = None
    if raw:
        try:
            cached_data = json.loads(raw)
        except Exception as exc:
            logger.warning("Failed to decode hall ticket cache: %s", exc)

    if not cached_data:
        return {
            "status": "not_available",
            "message": "Hall ticket is not currently available in cache.",
            "schedule": [],
        }

    if isinstance(cached_data, dict):
        return cached_data

    return {"status": "ok", "schedule": cached_data}


@router.get("/api/monitoring/status")
async def api_monitoring_status(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[dict[str, Any] | None, Depends(require_current_user)],
):
    """Retrieve live monitoring status of Telegram chats and SPARK daemon."""
    total_msg_res = await db.execute(select(func.count(Message.id)))
    total_messages = total_msg_res.scalar() or 0

    chats_res: Any = await db.execute(
        select(Message.chat_name, func.count(Message.id)).group_by(Message.chat_name)
    )
    active_chats = [{"name": row[0], "message_count": row[1]} for row in chats_res.all()]

    raw_chat_ids = os.getenv("SPARK_CHAT_IDS", "")
    monitored_chat_ids: list[int] = []
    for token in raw_chat_ids.replace(";", ",").split(","):
        token_s = token.strip()
        if token_s:
            try:
                monitored_chat_ids.append(int(token_s))
            except ValueError:
                pass

    spark_db_path = config.resolve_spark_db_path()
    spark_online = await asyncio.to_thread(os.path.exists, spark_db_path)
    gemini_model = os.getenv("GEMINI_MODEL") or config.GEMINI_MODEL
    spark_mode = os.getenv("SPARK_MODE") or "dry"

    return {
        "status": "online" if spark_online else "idle",
        "monitored_chat_ids": monitored_chat_ids,
        "total_monitored_chats": len(monitored_chat_ids),
        "total_saved_messages": total_messages,
        "active_chats": active_chats,
        "gemini_model": gemini_model,
        "spark_mode": spark_mode,
    }
