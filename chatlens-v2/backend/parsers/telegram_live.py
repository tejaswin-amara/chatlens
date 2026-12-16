"""Live Telegram message fetcher via Telethon."""

import logging
import os
import sys
from datetime import datetime

from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.types import User

try:
    from telethon.errors import (
        AuthKeyDuplicatedError,
        AuthKeyUnregisteredError,
        FloodWaitError,
        SessionExpiredError,
        SessionRevokedError,
    )
except ImportError:

    class AuthKeyDuplicatedError(Exception):  # type: ignore[no-redef]
        pass

    class AuthKeyUnregisteredError(Exception):  # type: ignore[no-redef]
        pass

    class SessionExpiredError(Exception):  # type: ignore[no-redef]
        pass

    class SessionRevokedError(Exception):  # type: ignore[no-redef]
        pass

    class FloodWaitError(Exception):  # type: ignore[no-redef]
        pass


try:
    from .. import config
except ImportError:
    _backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if _backend_dir not in sys.path:
        sys.path.append(_backend_dir)
    import config  # type: ignore[no-redef]

logger = logging.getLogger(__name__)

SESSION_NAME = "chatlens_session"


def _is_session_collision(exc: Exception) -> bool:
    """Return True if exception indicates an invalidated or colliding Telethon session."""
    return (
        isinstance(exc, (AuthKeyDuplicatedError, SessionRevokedError, SessionExpiredError))
        or "AuthKeyDuplicated" in type(exc).__name__
    )


def _sender_name(sender) -> str:
    if sender is None:
        return "Unknown"
    if isinstance(sender, User):
        parts = [sender.first_name or "", sender.last_name or ""]
        return " ".join(p for p in parts if p) or sender.username or "Unknown"
    return getattr(sender, "title", None) or getattr(sender, "username", None) or "Unknown"


def _get_client() -> TelegramClient:
    api_id = config.TELEGRAM_API_ID
    api_hash = config.TELEGRAM_API_HASH
    if not api_id or not api_hash:
        raise ValueError("TELEGRAM_API_ID and TELEGRAM_API_HASH must be set in .env")
    session_str = getattr(config, "TELEGRAM_SESSION_STRING", None) or os.getenv(
        "TELEGRAM_SESSION_STRING"
    )
    session = StringSession(session_str) if session_str else SESSION_NAME
    client = TelegramClient(session, int(api_id), api_hash)
    client.flood_sleep_threshold = 0  # Do not sleep, raise FloodWaitError immediately
    return client


async def check_status() -> bool:
    try:
        client = _get_client()
        await client.connect()
        auth = await client.is_user_authorized()
        await client.disconnect()
        return bool(auth)
    except Exception as exc:
        if _is_session_collision(exc):
            logger.warning("Telegram live session conflict or invalidation: %s", exc)
            return False
        logger.debug("Telegram check_status warning: %s", exc)
        return False


async def send_code(phone: str) -> str:
    """Send login code to phone, return phone_code_hash."""
    client = _get_client()
    try:
        await client.connect()
    except Exception as exc:
        if _is_session_collision(exc):
            logger.warning("Session collision on send_code: %s", exc)
            raise ValueError("Telegram session collision with active daemon session") from exc
        raise

    try:
        if await client.is_user_authorized():
            await client.disconnect()
            return "ALREADY_AUTHORIZED"
        sent = await client.send_code_request(phone)
        await client.disconnect()
        return sent.phone_code_hash
    except Exception:
        await client.disconnect()
        raise


async def verify_code(phone: str, code: str, phone_code_hash: str) -> bool:
    """Verify code and save session."""
    client = _get_client()
    try:
        await client.connect()
    except Exception as exc:
        if _is_session_collision(exc):
            logger.warning("Session collision on verify_code: %s", exc)
            return False
        raise

    try:
        if await client.is_user_authorized():
            return True
        await client.sign_in(phone, code, phone_code_hash=phone_code_hash)
        return True
    except Exception as exc:
        if _is_session_collision(exc):
            logger.warning("Session collision during sign_in: %s", exc)
            return False
        raise ValueError("Failed to verify Telegram authentication code") from exc
    finally:
        try:
            await client.disconnect()
        except Exception as exc:
            logger.debug("Client disconnect warning: %s", exc)


def _parse_allowlisted_chat_ids() -> set[int]:
    spark_chat_ids_raw = os.getenv("SPARK_CHAT_IDS", "")
    allowlisted_ids: set[int] = set()
    for token in spark_chat_ids_raw.replace(";", ",").split(","):
        token_str = token.strip()
        if token_str:
            try:
                allowlisted_ids.add(int(token_str))
            except ValueError:
                pass
    return allowlisted_ids


async def _fetch(chat_names: list[str] | None, limit: int) -> list[dict]:
    allowlisted_ids = _parse_allowlisted_chat_ids()
    if not chat_names and not allowlisted_ids:
        logger.warning(
            "SPARK_CHAT_IDS and chat_names are both empty; refusing unallowlisted live sync"
        )
        return []

    try:
        client = _get_client()
    except Exception as exc:
        logger.warning("Telegram client setup failed: %s", exc)
        return []

    try:
        await client.connect()
    except Exception as exc:
        if _is_session_collision(exc):
            logger.warning("Telegram live connection collision with active daemon: %s", exc)
            return []
        logger.error("Failed to connect to Telegram live: %s", exc)
        return []

    results: list[dict] = []
    try:
        try:
            authorized = await client.is_user_authorized()
        except Exception as exc:
            if _is_session_collision(exc):
                logger.warning("Telegram auth check collision with active daemon: %s", exc)
                return []
            raise

        if not authorized:
            raise PermissionError("Not authorized. Please login first.")

        dialogs = await client.get_dialogs()
        if chat_names:
            name_set = {n.lower() for n in chat_names}
            targets = [d for d in dialogs if d.name.lower() in name_set]
        else:
            targets = [d for d in dialogs if getattr(d, "id", None) in allowlisted_ids]

        for dialog in targets:
            try:
                async for msg in client.iter_messages(dialog, limit=limit):
                    if not msg.text:
                        continue
                    sender = await msg.get_sender() if msg.sender_id else None
                    results.append(
                        {
                            "platform": "telegram",
                            "chat_name": dialog.name or str(dialog.id),
                            "sender": _sender_name(sender),
                            "timestamp": msg.date.isoformat()
                            if isinstance(msg.date, datetime)
                            else str(msg.date),
                            "text": msg.text,
                            "reply_to": str(msg.reply_to_msg_id)
                            if msg.reply_to and msg.reply_to_msg_id
                            else None,
                            "forwarded_from": (
                                msg.forward.from_name or str(msg.forward.from_id)
                                if msg.forward
                                else None
                            ),
                        }
                    )
            except Exception as exc:
                if _is_session_collision(exc):
                    logger.warning(
                        "Session collision while reading dialog %s: %s",
                        getattr(dialog, "name", ""),
                        exc,
                    )
                    break
                logger.error("Error fetching dialog %s: %s", getattr(dialog, "name", ""), exc)
                if "FloodWait" in type(exc).__name__:
                    logger.warning("Hit rate limit, stopping sync early.")
                    break
    except Exception as exc:
        if _is_session_collision(exc):
            logger.warning("Session collision encountered during live fetch: %s", exc)
            return []
        raise
    finally:
        try:
            await client.disconnect()
        except Exception as exc:
            logger.debug("Client disconnect warning: %s", exc)

    return results
