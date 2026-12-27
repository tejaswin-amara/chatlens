import asyncio
import time
from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import respx

from src.config import settings
from src.erp.client import MARKS_URL, KLUERPClient
from src.timetable import Meta, Slot, Timetable, validate
from src.workspace.auth import GoogleWorkspaceAuth
from src.workspace.sheets_logger import SheetsLogger


def test_sheets_logger_heartbeat_empty_sheet_id():
    """Verify log_heartbeat immediately returns when sheet_id is empty, avoiding HTTP 400."""
    logger = SheetsLogger(sheet_id="")
    with patch.object(logger.auth, "get_sheets_service") as mock_service:
        logger.log_heartbeat()
        mock_service.assert_not_called()


def test_sheets_logger_heartbeat_whitespace_sheet_id():
    """Verify log_heartbeat strips whitespace and returns early without making requests."""
    logger = SheetsLogger(sheet_id="   ")
    with patch.object(logger.auth, "get_sheets_service") as mock_service:
        logger.log_heartbeat()
        mock_service.assert_not_called()


def test_sheets_logger_heartbeat_configured_sheet_id():
    """Verify log_heartbeat updates Status!A1 when sheet_id is present."""
    logger = SheetsLogger(sheet_id="test_sheet_123")
    mock_service = MagicMock()
    mock_values = MagicMock()
    mock_service.spreadsheets.return_value.values.return_value = mock_values
    mock_values.update.return_value.execute.return_value = {"updatedCells": 1}

    with patch.object(logger.auth, "get_sheets_service", return_value=mock_service):
        logger.log_heartbeat()
        mock_values.update.assert_called_once()
        args, kwargs = mock_values.update.call_args
        assert kwargs["spreadsheetId"] == "test_sheet_123"
        assert kwargs["range"] == "Status!A1"


def test_sheets_logger_init_preserves_empty_string(monkeypatch):
    """Verify explicit sheet_id='' is preserved even when settings.google_sheet_id is set."""
    monkeypatch.setattr(settings, "google_sheet_id", "configured_fallback_id")
    logger_empty = SheetsLogger(sheet_id="")
    assert logger_empty.sheet_id == ""
    assert not logger_empty.is_configured

    logger_none = SheetsLogger(sheet_id=None)
    assert logger_none.sheet_id == "configured_fallback_id"


def test_sheets_logger_unconfigured_guard_and_skips(monkeypatch):
    """Verify is_configured is False and methods skip cleanly when creds/sheet_id are missing."""
    mock_auth = MagicMock()
    mock_auth.b64_creds = None
    mock_auth.get_sheets_service.side_effect = ValueError("Unconfigured creds")

    # Empty or whitespace sheet_id
    logger_empty = SheetsLogger(sheet_id="", auth_adapter=mock_auth)
    assert not logger_empty.is_configured
    assert logger_empty.append_audit_log("sender", "msg", "INTENT", "SUCCESS") is None
    assert logger_empty.get_attendance() == []
    logger_empty.log_heartbeat()
    logger_empty._ensure_audit_tab(MagicMock())
    mock_auth.get_sheets_service.assert_not_called()

    # Unconfigured credentials with real auth adapter (where b64_creds is empty)
    from pydantic import SecretStr

    monkeypatch.setattr(settings, "google_credentials_base64", SecretStr(""))
    unconfigured_auth = GoogleWorkspaceAuth(b64_creds=SecretStr(""))
    logger_unconfigured = SheetsLogger(sheet_id="sheet123", auth_adapter=unconfigured_auth)
    assert not logger_unconfigured.is_configured
    assert logger_unconfigured.append_audit_log("sender", "msg", "INTENT", "SUCCESS") is None
    assert logger_unconfigured.get_attendance() == []
    logger_unconfigured.log_heartbeat()
    mock_service = MagicMock()
    logger_unconfigured._ensure_audit_tab(mock_service)
    mock_service.spreadsheets.assert_not_called()


def test_erp_client_is_session_expired():
    """Verify session expiration markers are correctly identified."""
    client = KLUERPClient(username="test_user", password="test_password")

    req = httpx.Request("GET", "https://newerp.kluniversity.in/dashboard")
    res_normal = httpx.Response(200, request=req, text="<div>Welcome Student</div>")
    assert not client._is_session_expired(res_normal)

    login_req = httpx.Request("GET", "https://newerp.kluniversity.in/index.php?r=site%2Flogin")
    res_login_redirect = httpx.Response(
        200,
        request=login_req,
        text="<div>Login</div>",
    )
    assert client._is_session_expired(res_login_redirect)

    res_form_marker = httpx.Response(
        200,
        request=req,
        text='<form id="login-form" action="/site/login"><input id="loginform-username"/></form>',
    )
    assert client._is_session_expired(res_form_marker)

    res_please_login = httpx.Response(
        200,
        request=req,
        text="""<div>Please login to continue to student portal</div>""",
    )
    assert client._is_session_expired(res_please_login)


def test_erp_client_status_codes_session_expired():
    """Verify HTTP 401 and 403 status codes are recognized as session expired."""
    client = KLUERPClient(username="test_user", password="test_password")
    req = httpx.Request("POST", "https://newerp.kluniversity.in/target")

    res_401 = httpx.Response(401, request=req, text="Unauthorized")
    assert client._is_session_expired(res_401)

    res_403 = httpx.Response(403, request=req, text="Forbidden")
    assert client._is_session_expired(res_403)


@pytest.mark.asyncio
@respx.mock
async def test_erp_client_fetch_page_session_recovery():
    """Verify fetch_page recovers transparently when session expires."""
    client = KLUERPClient(username="test_user", password="test_password")
    target_url = "https://newerp.kluniversity.in/target"

    route = respx.get(target_url).mock(
        side_effect=[
            httpx.Response(
                200,
                text='<form id="login-form"><input id="loginform-username"/></form>',
            ),
            httpx.Response(
                200,
                text='<div id="target-content">Verified Content</div>',
            ),
        ]
    )

    with patch.object(client, "login", new_callable=AsyncMock, return_value=True) as mock_login:
        content = await client.fetch_page(target_url)
        assert mock_login.called
        assert route.call_count == 2
        assert content == '<div id="target-content">Verified Content</div>'


@pytest.mark.asyncio
@respx.mock
async def test_erp_client_get_marks_session_recovery(tmp_path, monkeypatch):
    """Verify get_marks transparently recovers when POST returns expired session."""
    db_file = str(tmp_path / "test_spark.db")
    monkeypatch.setattr(settings, "spark_db", db_file)
    client = KLUERPClient(username="test_user", password="test_password")

    marks_html = """
    <html><body>
    <table>
      <tr>
        <th>Course Code</th><th>Course Name</th><th>Component</th>
        <th>Max Marks</th><th>Secured Marks</th>
      </tr>
      <tr>
        <td>25CS2103E</td><td>DSA-3</td><td>InSem1</td><td>50</td><td>42</td>
      </tr>
    </table>
    </body></html>
    """
    route = respx.post(MARKS_URL).mock(
        side_effect=[
            httpx.Response(401, text="Unauthorized"),
            httpx.Response(200, text=marks_html),
        ]
    )

    with patch.object(
        client,
        "fetch_page",
        new_callable=AsyncMock,
        return_value='<form name="_csrf" value="tok123"></form>',
    ):
        with patch.object(client, "login", new_callable=AsyncMock, return_value=True) as mock_login:
            records = await client.get_marks("29", "1")
            assert mock_login.called
            assert route.call_count == 2
            assert len(records) >= 1
            assert records[0]["course_code"] == "25CS2103E"
            assert records[0]["secured_marks"] == 42.0


@pytest.mark.asyncio
async def test_erp_client_marks_cache_offline_fallback(tmp_path, monkeypatch):
    """Verify get_marks falls back to SQLite table erp_marks_cache when request fails."""
    db_file = str(tmp_path / "test_spark.db")
    monkeypatch.setattr(settings, "spark_db", db_file)

    client = KLUERPClient(username="test_user", password="test_password")

    sample_records = [
        {
            "course_code": "25CS2103E",
            "course_name": "DSA-3",
            "component": "InSem1",
            "max_marks": 50,
            "secured_marks": 45.0,
            "percentage": 90.0,
        }
    ]
    # Save to SQLite table erp_marks_cache
    client._save_marks_cache("29", "1", sample_records)

    # Simulate network failure in fetch_page
    with patch.object(client, "fetch_page", side_effect=httpx.ConnectError("Network offline")):
        cached = await client.get_marks("29", "1")
        assert len(cached) == 1
        assert cached[0]["course_code"] == "25CS2103E"
        assert cached[0]["secured_marks"] == 45.0


@pytest.mark.asyncio
async def test_erp_client_login_lock_serialization():
    """Verify _login_lock serializes concurrent logins and skips redundant login."""
    client = KLUERPClient(username="test_user", password="test_password")
    assert isinstance(client._login_lock, asyncio.Lock)

    login_call_count = 0

    async def fake_login_internal():
        nonlocal login_call_count
        login_call_count += 1
        await asyncio.sleep(0.05)
        client._cookies = {"PHPSESSID": "fresh_session"}
        client._last_login_time = time.time()
        return True

    async def concurrent_login():
        start_wait = time.time()
        async with client._login_lock:
            if client._last_login_time > start_wait and client._cookies:
                return True
            return await fake_login_internal()

    results = await asyncio.gather(concurrent_login(), concurrent_login())
    assert all(results)
    assert login_call_count == 1


def test_timetable_room_normalization():
    """Verify validate() normalizes room strings with hyphens and spaces."""
    meta = Meta(
        term="T04",
        valid_from=date(2026, 1, 1),
        valid_to=date(2026, 12, 31),
        sample=False,
    )
    slots = [
        Slot(day="Mon", period=1, course="DSA", room="H-005", faculty="Dr. X"),
        Slot(day="Mon", period=2, course="OSSP", room="HC 15C", faculty="Dr. Y"),
    ]
    tt = Timetable(meta=meta, slots=slots)

    class DummyEvent:
        intent = "ROOM_OVERRIDE"
        target_date = "2026-03-23"  # Monday
        course_name = "DSA"
        period = "P1"
        room = "H005"

    verdict = validate(DummyEvent(), tt)
    assert not verdict.ok
    assert verdict.reason == "NO_CHANGE"

    class DummyEvent2:
        intent = "ROOM_OVERRIDE"
        target_date = "2026-03-23"  # Monday
        course_name = "OSSP"
        period = "P2"
        room = "HC-15C"

    verdict2 = validate(DummyEvent2(), tt)
    assert not verdict2.ok
    assert verdict2.reason == "NO_CHANGE"

    class DummyEvent3:
        intent = "ROOM_OVERRIDE"
        target_date = "2026-03-23"  # Monday
        course_name = "DSA"
        period = "P1"
        room = "H006"

    verdict3 = validate(DummyEvent3(), tt)
    assert verdict3.ok
    assert verdict3.reason == "OK"


@pytest.mark.asyncio
@respx.mock
async def test_erp_client_download_fee_receipt():
    client = KLUERPClient(username="test_user", password="test_password")

    pdf_bytes = b"%PDF-1.4 mock fee receipt data"
    url = (
        f"{client.base_url}/index.php?r=feepayments%2Fstudentfeeorderdetailsinfo"
        "%2Fdownloadreceipt&id=ORD-2026-9912"
    )
    respx.get(url).mock(return_value=httpx.Response(200, content=pdf_bytes))

    data = await client.download_fee_receipt("ORD-2026-9912")
    assert data == pdf_bytes


@pytest.mark.asyncio
async def test_erp_client_get_hall_ticket(tmp_path, monkeypatch):
    db_file = str(tmp_path / "test_spark.db")
    monkeypatch.setattr(settings, "spark_db", db_file)

    client = KLUERPClient(username="test_user", password="test_password")

    sample_html = """
    <html><body>
        <p>University Id: 2520090104</p>
        <p>Student Name: TEJASWIN AMARA</p>
        <table>
            <tr><th>Course Code</th><th>Exam Date</th><th>Room No</th></tr>
            <tr><td>25CS3112E</td><td>2027-01-25</td><td>H-005</td></tr>
        </table>
    </body></html>
    """

    with patch.object(client, "fetch_page", new_callable=AsyncMock, return_value=sample_html):
        ht = await client.get_hall_ticket()
        assert ht is not None
        assert ht["student_id"] == "2520090104"
        assert len(ht["exam_schedule"]) == 1
        assert ht["exam_schedule"][0]["course_code"] == "25CS3112E"


@pytest.mark.asyncio
async def test_erp_client_solve_captcha_singleton():
    from pydantic import SecretStr

    client = KLUERPClient(username="test_user", password="test_password")
    settings.gemini_api_key = SecretStr("mock_key")
    settings.gemini_model = "gemini-3.5-flash-lite"

    mock_model_res = MagicMock()
    mock_model_res.text = "7k4m"

    mock_genai_client = MagicMock()
    mock_genai_client.models.generate_content.return_value = mock_model_res

    with patch.object(client, "_get_genai_client", return_value=mock_genai_client):
        result = await client.solve_captcha(b"fake_png_bytes")
        assert result == "7k4m"
        mock_genai_client.models.generate_content.assert_called_once()


def test_workspace_auth_build_service_uses_authorized_http_timeout():
    """Verify _build_service wraps httplib2.Http(timeout=15) and sets cache_discovery=False."""
    auth = GoogleWorkspaceAuth()
    dummy_creds = MagicMock()
    mock_http = MagicMock()
    mock_authed_http = MagicMock()
    mock_service = MagicMock()

    with (
        patch.object(auth, "get_credentials", return_value=dummy_creds),
        patch("httplib2.Http", return_value=mock_http) as mock_http_cls,
        patch(
            "google_auth_httplib2.AuthorizedHttp", return_value=mock_authed_http
        ) as mock_authed_cls,
        patch("src.workspace.auth.build", return_value=mock_service) as mock_build,
    ):
        svc = auth._build_service("calendar", "v3")

    assert svc is mock_service
    mock_http_cls.assert_called_once_with(timeout=15)
    mock_authed_cls.assert_called_once_with(dummy_creds, http=mock_http)
    mock_build.assert_called_once_with(
        "calendar", "v3", http=mock_authed_http, cache_discovery=False
    )
    assert "credentials" not in mock_build.call_args.kwargs
