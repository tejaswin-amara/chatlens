import contextlib
import sqlite3
import threading
import time

from src.config import settings

_WAL_INITIALIZED_DBS: set[str] = set()
_WAL_LOCK = threading.Lock()


def get_connection(db_path: str | None = None):
    target_db = db_path or settings.spark_db
    conn = sqlite3.connect(target_db, isolation_level=None)
    if target_db not in _WAL_INITIALIZED_DBS:
        with _WAL_LOCK:
            if target_db not in _WAL_INITIALIZED_DBS:
                conn.execute("PRAGMA journal_mode = WAL;")
                _WAL_INITIALIZED_DBS.add(target_db)
    conn.execute("PRAGMA busy_timeout = 5000;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA journal_size_limit = 67108864;")
    conn.execute("PRAGMA cache_size = -32000;")
    conn.execute("PRAGMA temp_store = MEMORY;")
    return contextlib.closing(conn)


def record_write(kind: str, event_id: str, prior_json: str, db_path: str | None = None) -> None:
    from src.utils.redaction import redact_pii

    safe_prior = redact_pii(prior_json)
    with get_connection(db_path) as conn:
        conn.execute(
            "INSERT INTO writes (ts, kind, event_id, prior_json) VALUES (?, ?, ?, ?)",
            (time.time(), kind, event_id, safe_prior),
        )
