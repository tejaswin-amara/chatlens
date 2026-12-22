"""Property-based (Hypothesis), Polyfactory, and pytest-socket isolation tests."""

from __future__ import annotations

import socket
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import settings as h_settings
from hypothesis import strategies as st
from polyfactory.factories.pydantic_factory import ModelFactory
from pytest_socket import SocketBlockedError, SocketConnectBlockedError

from src.parsing.regex_parser import RegexParser
from src.parsing.schemas import ExtractedAcademicEvent
from src.utils import clock

BACKEND_DIR = Path(__file__).resolve().parent.parent / "chatlens-v2" / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from routers.chats import _csv_safe  # noqa: E402


class ExtractedAcademicEventFactory(ModelFactory[ExtractedAcademicEvent]):
    """Type-driven Polyfactory generator for ExtractedAcademicEvent."""


@given(
    text=st.text(max_size=300),
    ref_dt=st.datetimes(
        min_value=datetime(2025, 1, 1),
        max_value=datetime(2028, 12, 31),
    ),
)
@h_settings(max_examples=75, deadline=None)
def test_property_regex_parser_never_crashes(text: str, ref_dt: datetime) -> None:
    """Tier-1 regex parser handles arbitrary Unicode inputs without raising."""
    result = RegexParser.parse(text, message_date=ref_dt.replace(tzinfo=UTC))
    assert result is None or isinstance(result, ExtractedAcademicEvent)


@given(
    dt=st.datetimes(
        min_value=datetime(2020, 1, 1),
        max_value=datetime(2030, 12, 31),
    ),
    aware=st.booleans(),
)
@h_settings(max_examples=75, deadline=None)
def test_property_clock_to_ist_offset_and_utc_shift(dt: datetime, aware: bool) -> None:
    """clock.to_ist always returns +05:30 IST with exact UTC delta."""
    src_dt = dt.replace(tzinfo=UTC) if aware else dt
    ist_dt = clock.to_ist(src_dt)
    assert ist_dt.tzinfo == clock.IST
    assert ist_dt.utcoffset() == timedelta(hours=5, minutes=30)
    assert ist_dt.replace(tzinfo=None) - dt == timedelta(hours=5, minutes=30)


@given(val=st.one_of(st.none(), st.text(max_size=80), st.integers()))
@h_settings(max_examples=100, deadline=None)
def test_property_csv_safe_neutralizes_formula_prefixes(val: object) -> None:
    """CSV export neutralizes spreadsheet formula prefixes =, +, -, @, tab, CR."""
    out = _csv_safe(val)
    raw = "" if val is None else str(val)
    if raw.startswith(("=", "+", "-", "@", "\t", "\r")):
        assert out == f"'{raw}"
    else:
        assert out == raw


def test_polyfactory_event_roundtrip_and_batch() -> None:
    """Polyfactory generates valid ExtractedAcademicEvent objects that round-trip JSON."""
    batch = ExtractedAcademicEventFactory.batch(5)
    assert len(batch) == 5
    for ev in batch:
        restored = ExtractedAcademicEvent.model_validate_json(ev.model_dump_json())
        assert restored == ev


def test_pytest_socket_blocks_external_hosts() -> None:
    """Invariant 6: pytest-socket prevents outbound connections to non-loopback hosts."""
    with pytest.raises((SocketBlockedError, SocketConnectBlockedError)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.connect(("93.184.216.34", 443))
        finally:
            sock.close()
