"""KLU ERP client for authenticating against newerp.kluniversity.in and scraping academic data."""

import asyncio
import json
import re
import time
import urllib.parse
from typing import Any

import httpx

from src.config import settings
from src.erp.captcha_onnx import solve_captcha_onnx
from src.erp.scrapers import (
    parse_attendance_records,
    parse_cgpa_records,
    parse_fee_records,
    parse_hall_ticket_records,
    parse_marks_records,
    parse_timetable_records,
)
from src.utils import clock
from src.utils.db import get_connection
from src.utils.deduplication import deduplicator
from src.utils.logging import get_logger

logger = get_logger(__name__)

ERP_BASE_URL = "https://newerp.kluniversity.in"
_ERP_ALLOWED_HOST = "newerp.kluniversity.in"
_MAX_ERP_REDIRECTS = 5


def _validate_erp_url(url: str) -> str:
    """Validate that a URL uses HTTPS on the exact newerp.kluniversity.in origin."""
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port is not None
        or "@" in parsed.netloc
        or ":" in parsed.netloc
        or (parsed.hostname or "").lower() != _ERP_ALLOWED_HOST
    ):
        raise ValueError(f"Disallowed ERP URL origin: {url!r}")
    return url


def _resolve_erp_url(base_url: str, raw_url: str) -> str:
    """Resolve a relative or absolute ERP URL and enforce the exact origin allowlist."""
    _validate_erp_url(base_url)
    candidate = raw_url.strip()
    if not candidate:
        raise ValueError("Empty ERP URL")
    resolved = urllib.parse.urljoin(f"{base_url.rstrip('/')}/", candidate)
    return _validate_erp_url(resolved)


def _validate_final_response_url(res: httpx.Response) -> None:
    """Verify the final response URL stays on the allowed ERP origin when available."""
    try:
        final_url = str(res.url)
    except RuntimeError:
        final_url = ""
    if final_url:
        _validate_erp_url(final_url)


async def _get_same_origin(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    """Perform an HTTP GET while validating the initial URL and every redirect target."""
    current_url = _validate_erp_url(url)
    for _ in range(_MAX_ERP_REDIRECTS + 1):
        res = await client.get(current_url, headers=headers, follow_redirects=False)
        if getattr(res, "is_redirect", False) and "location" in res.headers:
            current_url = _resolve_erp_url(current_url, res.headers["location"])
            continue
        _validate_final_response_url(res)
        return res
    raise ValueError(f"Exceeded maximum redirects ({_MAX_ERP_REDIRECTS}) for ERP URL")


async def _post_same_origin(
    client: httpx.AsyncClient,
    url: str,
    *,
    data: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    """Perform an HTTP POST while validating initial URL, redirect targets, and final origin."""
    current_url = _validate_erp_url(url)
    method = "POST"
    post_data = data
    for _ in range(_MAX_ERP_REDIRECTS + 1):
        if method == "POST":
            res = await client.post(
                current_url, data=post_data, headers=headers, follow_redirects=False
            )
        else:
            res = await client.get(current_url, headers=headers, follow_redirects=False)
        if getattr(res, "is_redirect", False) and "location" in res.headers:
            current_url = _resolve_erp_url(current_url, res.headers["location"])
            if res.status_code in (301, 302, 303):
                method = "GET"
                post_data = None
            elif res.status_code in (307, 308):
                pass
            else:
                method = "GET"
                post_data = None
            continue
        _validate_final_response_url(res)
        return res
    raise ValueError(f"Exceeded maximum redirects ({_MAX_ERP_REDIRECTS}) for ERP URL")


LOGIN_URL = f"{ERP_BASE_URL}/index.php?r=site%2Flogin"
ATTENDANCE_INPUT_URL = (
    f"{ERP_BASE_URL}/index.php?r=studentattendance%2Fstudentdailyattendance%2Fsearchgetinput"
)
ATTENDANCE_URL = (
    f"{ERP_BASE_URL}/index.php?r=studentattendance%2Fstudentdailyattendance%2Fcourselist"
)
TIMETABLE_URL = f"{ERP_BASE_URL}/index.php"
MARKS_URL = (
    f"{ERP_BASE_URL}/index.php?r=studentinfo%2Fstudentendexamresult%2Fgetstudentinternalmarks"
)
CGPA_URL = f"{ERP_BASE_URL}/index.php?r=studentinfo%2Fstudentendexamresult%2Fsearchgetmycgpa"
FEE_URL = f"{ERP_BASE_URL}/index.php?r=feepayments%2Fstudentfeeorderdetailsinfo%2Fmy_fee_orders"
FEE_RECEIPT_URL = (
    f"{ERP_BASE_URL}/index.php?r=feepayments%2Fstudentfeeorderdetailsinfo%2Fdownloadreceipt"
)
HALL_TICKET_URL = f"{ERP_BASE_URL}/index.php?r=examsection%2Fhallticket%2Fstud_my_hallticket"
CAPTCHA_REFRESH_URL = f"{ERP_BASE_URL}/index.php?r=site%2Fcaptcha&refresh=1"
EXAM_SEATING_URL = (
    f"{ERP_BASE_URL}/index.php?r=examsection%2Fexam-invigilator-student-room-allotment-info"
    f"%2Fstud_my_seating_plan"
)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


class KLUERPClient:
    def __init__(
        self,
        username: str | None = None,
        password: str | None = None,
        base_url: str = ERP_BASE_URL,
    ) -> None:
        self.username = username or settings.erp_username
        self.password = password or settings.erp_password.get_secret_value()
        self.base_url = _validate_erp_url(base_url).rstrip("/")
        self._cookies: dict[str, str] = {}
        self._login_lock = asyncio.Lock()
        self._last_login_time: float = 0.0
        self._genai_client: Any = None

    def _get_genai_client(self) -> Any:
        if self._genai_client is None and settings.gemini_api_key.get_secret_value():
            from google import genai

            self._genai_client = genai.Client(api_key=settings.gemini_api_key.get_secret_value())
        return self._genai_client

    def _save_marks_cache(
        self, academic_year: str, semester_id: str, records: list[dict[str, Any]]
    ) -> None:
        try:
            key = f"{academic_year}:{semester_id}"
            data_json = json.dumps(records)
            now = time.time()
            with get_connection() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS erp_marks_cache (
                        key TEXT PRIMARY KEY,
                        academic_year TEXT,
                        semester_id TEXT,
                        data TEXT,
                        updated REAL
                    )
                    """
                )
                conn.execute(
                    """
                    INSERT OR REPLACE INTO erp_marks_cache
                    (key, academic_year, semester_id, data, updated)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (key, academic_year, semester_id, data_json, now),
                )
            deduplicator.meta_set("erp_marks_cache", data_json)
        except Exception as e:
            logger.debug("Failed to save marks cache", error=str(e))

    def _get_cached_marks(self, academic_year: str, semester_id: str) -> list[dict[str, Any]]:
        try:
            key = f"{academic_year}:{semester_id}"
            with get_connection() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS erp_marks_cache (
                        key TEXT PRIMARY KEY,
                        academic_year TEXT,
                        semester_id TEXT,
                        data TEXT,
                        updated REAL
                    )
                    """
                )
                row = conn.execute(
                    """
                    SELECT data FROM erp_marks_cache
                    WHERE key = ? OR (academic_year = ? AND semester_id = ?)
                    """,
                    (key, academic_year, semester_id),
                ).fetchone()
                if row and row[0]:
                    records = json.loads(row[0])
                    if isinstance(records, list):
                        return records
        except Exception as e:
            logger.debug("Failed to query erp_marks_cache table", error=str(e))

        cached = deduplicator.meta_get("erp_marks_cache")
        if cached:
            try:
                records = json.loads(cached)
                if isinstance(records, list):
                    return records
            except Exception as e:
                logger.debug("Failed to decode cached ERP marks from meta", error=str(e))
        return []

    def _load_cached_session(self) -> None:
        # Cookies are kept strictly in memory (never persisted unencrypted to SQLite).
        return

    def _save_session(self) -> None:
        # Cookies are kept strictly in memory (never persisted unencrypted to SQLite).
        return

    def _get_http_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT},
            cookies=self._cookies,
            timeout=15.0,
            follow_redirects=False,
        )

    async def solve_captcha(self, image_bytes: bytes) -> str:
        """Solves the KLU ERP captcha via local ONNX OCR first, then budgeted Gemini Vision."""
        local_solution = await asyncio.to_thread(solve_captcha_onnx, image_bytes)
        if local_solution:
            logger.info("Solved ERP captcha via local ONNX OCR", length=len(local_solution))
            return local_solution

        if not settings.gemini_api_key.get_secret_value():
            logger.warning("No Gemini API key configured for ERP captcha solving")
            return ""

        try:
            from google.genai import types

            today = clock.today_ist().strftime("%Y-%m-%d")
            if not deduplicator.check_and_increment_llm_budget(today, settings.gemini_daily_budget):
                logger.warning("LLM daily budget exhausted; skipping ERP captcha OCR")
                return ""

            client = self._get_genai_client()
            if not client:
                return ""

            image_part = types.Part.from_bytes(data=image_bytes, mime_type="image/png")
            prompt = (
                "You are an optical character recognition engine specialized in distorted "
                "security captchas.\n"
                "Read the 4 to 6 characters displayed in this captcha image.\n"
                "Disambiguate visually confusing character pairs:\n"
                "- Differentiate '0' (digit zero) vs 'o' / 'O' (letter o)\n"
                "- Differentiate '1' (digit one) vs 'l' (lowercase L) vs 'i' / 'I' (letter i)\n"
                "- Differentiate '8' (digit eight) vs 'b' / 'B'\n"
                "- Differentiate '5' (digit five) vs 's' / 'S'\n"
                "- Differentiate '2' (digit two) vs 'z' / 'Z'\n"
                "Return ONLY the plain alphanumeric characters in lowercase "
                "without spaces, quotes, or punctuation."
            )

            res = await asyncio.to_thread(
                client.models.generate_content,
                model=settings.gemini_model,
                contents=[image_part, prompt],
            )
            raw = (res.text or "").strip().lower()
            cleaned = re.sub(r"[^a-z0-9]", "", raw)
            logger.info("Solved ERP captcha", length=len(cleaned))
            return cleaned
        except Exception as e:
            logger.error("Failed to solve ERP captcha", error=str(e))
            return ""

    async def login(self, max_retries: int = 3) -> bool:
        """Logs into newerp.kluniversity.in with CSRF token extraction and captcha solving."""
        if not self.username or not self.password:
            logger.warning("Missing ERP credentials. Set ERP_USERNAME and ERP_PASSWORD in .env")
            return False

        start_wait = time.time()
        async with self._login_lock:
            if self._last_login_time > start_wait and self._cookies:
                logger.info("ERP session already refreshed by concurrent task")
                return True

            for attempt in range(1, max_retries + 1):
                try:
                    async with httpx.AsyncClient(
                        headers={"User-Agent": USER_AGENT}, timeout=15.0, follow_redirects=False
                    ) as client:
                        # 1. Fetch login page
                        login_res = await _get_same_origin(client, LOGIN_URL)
                        html = login_res.text

                        # 2. Extract CSRF token
                        csrf_match = re.search(
                            r'name=["\']_csrf["\'][^>]*value=["\']([^"\']+)["\']', html
                        )
                        csrf_token = csrf_match.group(1) if csrf_match else ""
                        if not csrf_token:
                            logger.error("Failed to find _csrf token in ERP login page")
                            return False

                        # 3. Extract Captcha image URL
                        captcha_match = re.search(
                            r'id=["\']loginFormCaptcha-image["\'][^>]*src=["\']([^"\']+)["\']',
                            html,
                        )
                        if not captcha_match:
                            logger.error("Failed to find captcha image element")
                            return False

                        captcha_src = captcha_match.group(1).replace("&amp;", "&")
                        captcha_url = _resolve_erp_url(self.base_url, captcha_src)

                        # 4. Download captcha image
                        img_res = await _get_same_origin(
                            client, captcha_url, headers={"Referer": LOGIN_URL}
                        )
                        captcha_solution = await self.solve_captcha(img_res.content)

                        # Captcha refresh fallback if first solution is empty
                        if not captcha_solution:
                            logger.warning(
                                "Empty captcha solution; refreshing captcha", attempt=attempt
                            )
                            try:
                                ref_res = await _get_same_origin(
                                    client,
                                    CAPTCHA_REFRESH_URL,
                                    headers={
                                        "Referer": LOGIN_URL,
                                        "X-Requested-With": "XMLHttpRequest",
                                    },
                                )
                                if ref_res.status_code == 200:
                                    ref_data = ref_res.json()
                                    ref_u = ref_data.get("url", "")
                                    if ref_u:
                                        ref_full = _resolve_erp_url(self.base_url, str(ref_u))
                                        new_img = await _get_same_origin(
                                            client, ref_full, headers={"Referer": LOGIN_URL}
                                        )
                                        captcha_solution = await self.solve_captcha(new_img.content)
                            except ValueError as sec_err:
                                logger.warning(
                                    "Blocked disallowed ERP URL during captcha refresh",
                                    error=str(sec_err),
                                )
                                return False
                            except Exception as ref_err:
                                logger.debug("Captcha refresh failed", error=str(ref_err))

                        if not captcha_solution:
                            logger.warning("Empty captcha solution after retry", attempt=attempt)
                            continue

                        # 5. POST login credentials
                        form_data = {
                            "_csrf": csrf_token,
                            "LoginForm[username]": self.username,
                            "LoginForm[password]": self.password,
                            "LoginForm[captcha]": captcha_solution,
                            "LoginForm[rememberMe]": "1",
                            "login-button": "",
                        }

                        post_res = await _post_same_origin(
                            client,
                            LOGIN_URL,
                            data=form_data,
                            headers={"Referer": LOGIN_URL},
                        )

                        # Successful login redirects away or contains dashboard markers
                        if "site/login" not in str(post_res.url) and (
                            "Dashboard" in post_res.text
                            or "Welcome" in post_res.text
                            or "Logout" in post_res.text
                        ):
                            self._cookies = {k: v for k, v in client.cookies.items()}
                            self._save_session()
                            self._last_login_time = time.time()
                            logger.info(
                                "Successfully authenticated to KLU ERP", username=self.username
                            )
                            return True

                        if "Incorrect username or password" in post_res.text:
                            logger.error("Invalid ERP username or password")
                            return False

                        logger.warning(
                            "ERP login attempt failed (possibly wrong captcha)", attempt=attempt
                        )

                except ValueError as sec_err:
                    logger.warning(
                        "Blocked disallowed ERP URL during login",
                        attempt=attempt,
                        error=str(sec_err),
                    )
                    return False

                except Exception as e:
                    logger.warning("ERP login attempt exception", attempt=attempt, error=str(e))

            return False

    def _is_session_expired(self, res: httpx.Response) -> bool:
        if res.status_code in (401, 403):
            return True
        if getattr(res, "is_redirect", False):
            location = str(res.headers.get("location", "")).lower()
            if "site/login" in location or "site%2flogin" in location:
                return True
        url_str = str(res.url)
        if hasattr(res, "request") and res.request and (not url_str or url_str == "https://"):
            url_str = str(res.request.url)
        url_lower = url_str.lower()
        return (
            "site/login" in url_lower
            or "site%2flogin" in url_lower
            or "please login" in res.text.lower()
            or 'id="login-form"' in res.text
            or 'id="loginform-username"' in res.text
        )

    async def fetch_page(self, url: str) -> str:
        """Fetches an ERP page using authenticated session cookies."""
        safe_url = _validate_erp_url(url)
        async with self._get_http_client() as client:
            res = await _get_same_origin(client, safe_url)
            if self._is_session_expired(res):
                logger.info("ERP session expired. Re-authenticating...")
                logged_in = await self.login()
                if not logged_in:
                    return ""
                async with self._get_http_client() as fresh_client:
                    fresh_res = await _get_same_origin(fresh_client, safe_url)
                    return fresh_res.text
            return res.text

    async def get_attendance(
        self,
        academic_year: str = "29",
        semester_id: str = "2",
        *,
        update_cache: bool = True,
    ) -> list[dict[str, Any]]:
        """Scrapes and returns verified course-wise attendance metrics."""
        try:
            search_html = await self.fetch_page(ATTENDANCE_INPUT_URL)
            csrf_m = re.search(r'name=["\']_csrf["\'][^>]*value=["\']([^"\']+)["\']', search_html)
            csrf = csrf_m.group(1) if csrf_m else ""

            async with self._get_http_client() as client:
                res = await _post_same_origin(
                    client,
                    ATTENDANCE_URL,
                    data={
                        "_csrf": csrf,
                        "DynamicModel[academicyear]": academic_year,
                        "DynamicModel[semesterid]": semester_id,
                    },
                    headers={
                        "X-Requested-With": "XMLHttpRequest",
                        "Referer": ATTENDANCE_INPUT_URL,
                    },
                )
                if self._is_session_expired(res):
                    logger.info("ERP session expired during attendance query. Re-authenticating...")
                    if await self.login():
                        search_html = await self.fetch_page(ATTENDANCE_INPUT_URL)
                        csrf_m = re.search(
                            r'name=["\']_csrf["\'][^>]*value=["\']([^"\']+)["\']', search_html
                        )
                        csrf = csrf_m.group(1) if csrf_m else ""
                        async with self._get_http_client() as fresh_client:
                            res = await _post_same_origin(
                                fresh_client,
                                ATTENDANCE_URL,
                                data={
                                    "_csrf": csrf,
                                    "DynamicModel[academicyear]": academic_year,
                                    "DynamicModel[semesterid]": semester_id,
                                },
                                headers={
                                    "X-Requested-With": "XMLHttpRequest",
                                    "Referer": ATTENDANCE_INPUT_URL,
                                },
                            )
                records = parse_attendance_records(res.text)
                if records:
                    if update_cache:
                        deduplicator.meta_set("erp_attendance_cache", json.dumps(records))
                    return records
        except Exception as e:
            logger.error("Failed to query ERP attendance", error=str(e))

        cached = deduplicator.meta_get("erp_attendance_cache")
        if cached:
            try:
                return json.loads(cached)
            except Exception as e:
                logger.debug("Failed to decode cached ERP attendance", error=str(e))
        return []

    async def get_timetable(
        self,
        academic_year: str = "29",
        semester_id: str = "2",
        *,
        update_cache: bool = True,
    ) -> list[dict[str, Any]]:
        """Scrapes and returns official weekly timetable matrix from KLU ERP."""
        try:
            tt_route = (
                "timetables/universitymasteracademictimetableview/individualstudenttimetableget"
            )
            tt_url = (
                f"{TIMETABLE_URL}?r={tt_route}&"
                f"UniversityMasterAcademicTimetableView[academicyear]={academic_year}&"
                f"UniversityMasterAcademicTimetableView[semesterid]={semester_id}"
            )
            html = await self.fetch_page(tt_url)
            records = parse_timetable_records(html)
            if records:
                if update_cache:
                    deduplicator.meta_set("erp_timetable_cache", json.dumps(records))
                return records
        except Exception as e:
            logger.error("Failed to query ERP timetable", error=str(e))

        cached = deduplicator.meta_get("erp_timetable_cache")
        if cached:
            try:
                return json.loads(cached)
            except Exception as e:
                logger.debug("Failed to decode cached ERP timetable", error=str(e))
        return []

    async def get_marks(
        self,
        academic_year: str = "29",
        semester_id: str = "2",
        *,
        update_cache: bool = True,
    ) -> list[dict[str, Any]]:
        """Scrapes and returns internal assessment marks."""
        try:
            marks_page = await self.fetch_page(MARKS_URL)
            csrf_m = re.search(r'name=["\']_csrf["\'][^>]*value=["\']([^"\']+)["\']', marks_page)
            csrf = csrf_m.group(1) if csrf_m else ""

            async with self._get_http_client() as client:
                res = await _post_same_origin(
                    client,
                    MARKS_URL,
                    data={
                        "_csrf": csrf,
                        "DynamicModel[academicyear]": academic_year,
                        "DynamicModel[semester]": semester_id,
                    },
                    headers={"Referer": MARKS_URL},
                )
                if self._is_session_expired(res):
                    logger.info("ERP session expired during marks query. Re-authenticating...")
                    if await self.login():
                        marks_page = await self.fetch_page(MARKS_URL)
                        csrf_m = re.search(
                            r'name=["\']_csrf["\'][^>]*value=["\']([^"\']+)["\']', marks_page
                        )
                        csrf = csrf_m.group(1) if csrf_m else ""
                        async with self._get_http_client() as fresh_client:
                            res = await _post_same_origin(
                                fresh_client,
                                MARKS_URL,
                                data={
                                    "_csrf": csrf,
                                    "DynamicModel[academicyear]": academic_year,
                                    "DynamicModel[semester]": semester_id,
                                },
                                headers={"Referer": MARKS_URL},
                            )
                records = parse_marks_records(res.text)
                if records:
                    if update_cache:
                        self._save_marks_cache(academic_year, semester_id, records)
                    return records
        except Exception as e:
            logger.error("Failed to query ERP marks", error=str(e))

        cached = self._get_cached_marks(academic_year, semester_id)
        if cached:
            return cached
        return []

    async def get_cgpa(self) -> list[dict[str, Any]]:
        """Scrapes and returns official academic grades, grade points and CGPA records."""
        try:
            html = await self.fetch_page(CGPA_URL)
            return parse_cgpa_records(html)
        except Exception as e:
            logger.error("Failed to query ERP CGPA", error=str(e))
            return []

    async def get_fee_orders(self) -> list[dict[str, Any]]:
        """Scrapes and returns fee order payment records."""
        try:
            html = await self.fetch_page(FEE_URL)
            if not html:
                return []
            return parse_fee_records(html)
        except Exception as e:
            logger.error("Failed to query ERP fee orders", error=str(e))
            return []

    async def get_exam_seating(self) -> list[dict[str, Any]]:
        """Scrapes exam room and seating allocations from KLU ERP."""
        try:
            html = await self.fetch_page(EXAM_SEATING_URL)
            if not html:
                return []
            from src.erp.scrapers import parse_generic_tables

            tables = parse_generic_tables(html)
            records: list[dict[str, Any]] = []
            for table in tables:
                for row in table:
                    row_str = " ".join(str(v) for v in row.values()).lower()
                    if "no results found" in row_str:
                        continue
                    c_code = row.get("Course Code") or row.get("course_code", "")
                    room = row.get("Room No") or row.get("room_no", "")
                    e_date = row.get("Exam Date") or row.get("exam_date", "")
                    slot = row.get("Exam Slot") or row.get("exam_slot", "")
                    e_type = row.get("Exam Type") or row.get("exam_type", "")
                    if c_code or room or e_date:
                        records.append(
                            {
                                "course_code": c_code,
                                "room_no": room,
                                "exam_date": e_date,
                                "exam_slot": slot,
                                "exam_type": e_type,
                            }
                        )
            return records
        except Exception as e:
            logger.warning("Failed to query ERP exam seating", error=str(e))
            return []

    async def download_fee_receipt(self, order_id: str) -> bytes | None:
        """Download binary PDF fee payment receipt for a given order ID."""
        try:
            encoded_order_id = urllib.parse.quote(str(order_id), safe="")
            url = _validate_erp_url(
                f"{self.base_url}/index.php?r=feepayments%2Fstudentfeeorderdetailsinfo"
                f"%2Fdownloadreceipt&id={encoded_order_id}"
            )
            async with self._get_http_client() as client:
                res = await _get_same_origin(client, url)
                if self._is_session_expired(res):
                    logger.info("ERP session expired during receipt download. Re-authenticating...")
                    if await self.login():
                        async with self._get_http_client() as fresh_client:
                            res = await _get_same_origin(fresh_client, url)
                if (
                    res.status_code == 200
                    and len(res.content) > 0
                    and not self._is_session_expired(res)
                ):
                    return res.content
                logger.warning(
                    "Failed to download fee receipt or empty content",
                    order_id=order_id,
                    status=res.status_code,
                )
                return None
        except Exception as e:
            logger.error("Error downloading ERP fee receipt", order_id=order_id, error=str(e))
            return None

    async def get_hall_ticket(self) -> dict[str, Any] | None:
        """Scrapes and returns verified hall ticket details and exam schedule."""
        try:
            html = await self.fetch_page(HALL_TICKET_URL)
            if not html:
                return None

            records = parse_hall_ticket_records(html)
            if records and (records.get("student_id") or records.get("exam_schedule")):
                deduplicator.meta_set("erp_hall_ticket_cache", json.dumps(records))
                return records
        except Exception as e:
            logger.error("Failed to query ERP hall ticket", error=str(e))

        cached = deduplicator.meta_get("erp_hall_ticket_cache")
        if cached:
            try:
                return json.loads(cached)
            except Exception as e:
                logger.debug("Failed to decode cached ERP hall ticket", error=str(e))
        return None


klu_erp = KLUERPClient()
