"""Google Calendar Adapter for timetable room overrides and holiday event syncing."""

import json
import re
from datetime import datetime, timedelta
from typing import Any

from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from src.config import settings
from src.timetable import PERIOD_TIMES
from src.utils import clock
from src.utils.db import record_write
from src.utils.logging import get_logger
from src.workspace.auth import workspace_auth

logger = get_logger(__name__)

_PERIOD_START_END: dict[int, tuple[str, str]] = {
    p: (f"{sh:02d}:{sm:02d}", f"{eh:02d}:{em:02d}")
    for p, (_, _, sh, sm, eh, em) in PERIOD_TIMES.items()
}
_P_START_RE = re.compile(r"P(\d+)")
_P_END_RE = re.compile(r"-P(\d+)")


class CalendarSync:
    def __init__(self, calendar_id: str | None = None, auth_adapter: Any = None) -> None:
        self.calendar_id = calendar_id or settings.google_calendar_id
        self.auth = auth_adapter or workspace_auth

    def _find_matching_event(
        self,
        service: Any,
        course_name: str | None,
        course_code: str | None,
        target_date: str,
        period: str | None = None,
    ) -> dict[str, Any]:
        """Locate the single matching Google Calendar event for a course/date/period."""
        dt = datetime.strptime(target_date, "%Y-%m-%d")
        time_min = dt.replace(hour=0, minute=0, second=0).isoformat() + "Z"
        time_max = dt.replace(hour=23, minute=59, second=59).isoformat() + "Z"

        events_result = (
            service.events()
            .list(
                calendarId=self.calendar_id,
                timeMin=time_min,
                timeMax=time_max,
                timeZone="Asia/Kolkata",
                singleEvents=True,
                orderBy="startTime",
            )
            .execute()
        )
        items = events_result.get("items", [])

        search_terms = [t.upper() for t in (course_code, course_name) if t]
        matched_events: list[dict[str, Any]] = []

        period_start = None
        period_end = None
        if period:
            m = _P_START_RE.search(period)
            m_end = _P_END_RE.search(period)
            if m:
                p_start = int(m.group(1))
                p_end = int(m_end.group(1)) if m_end else p_start

                if p_start in _PERIOD_START_END and p_end in _PERIOD_START_END:
                    start_str = _PERIOD_START_END[p_start][0]
                    end_str = _PERIOD_START_END[p_end][1]
                    period_start = datetime.strptime(
                        f"{target_date} {start_str}", "%Y-%m-%d %H:%M"
                    ) - timedelta(minutes=1)
                    period_end = datetime.strptime(
                        f"{target_date} {end_str}", "%Y-%m-%d %H:%M"
                    ) + timedelta(minutes=1)
                elif "14:20" in period:
                    period_start = datetime.strptime(
                        f"{target_date} 14:20", "%Y-%m-%d %H:%M"
                    ) - timedelta(minutes=1)
                    period_end = datetime.strptime(
                        f"{target_date} 15:10", "%Y-%m-%d %H:%M"
                    ) + timedelta(minutes=1)

        if search_terms:
            for item in items:
                summary = item.get("summary", "").upper()
                description = item.get("description", "").upper()
                text_to_search = f"{summary} {description}"
                if any(term in text_to_search for term in search_terms):
                    if period_start and period_end:
                        start_time_str = item.get("start", {}).get("dateTime")
                        if start_time_str:
                            start_time = clock.to_ist(
                                datetime.fromisoformat(start_time_str.replace("Z", "+00:00"))
                            ).replace(tzinfo=None)
                            if period_start <= start_time <= period_end:
                                matched_events.append(item)
                    else:
                        matched_events.append(item)

        if len(matched_events) == 0:
            raise LookupError(
                f"No events found matching course {course_code or course_name} and period {period}"
            )
        if len(matched_events) > 1:
            raise LookupError(
                f"Multiple events found matching course {course_code or course_name} "
                f"and period {period}"
            )
        return matched_events[0]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception(lambda e: not isinstance(e, LookupError)),
    )
    def update_class_room(
        self,
        course_name: str | None,
        course_code: str | None,
        new_room: str,
        target_date: str,
        period: str | None = None,
    ) -> dict[str, Any]:
        service = self.auth.get_calendar_service()
        matched_event = self._find_matching_event(
            service, course_name, course_code, target_date, period
        )

        reminders_override = {
            "useDefault": False,
            "overrides": [{"method": "popup", "minutes": 10}],
        }

        prior_state = {
            "location": matched_event.get("location"),
            "reminders": matched_event.get("reminders"),
            "extendedProperties": matched_event.get("extendedProperties"),
        }

        event_id = matched_event["id"]
        if matched_event.get("location", "") == f"Room {new_room}":
            return matched_event

        patch_body = {
            "location": f"Room {new_room}",
            "reminders": reminders_override,
            "extendedProperties": {"private": {"spark_override": "1"}},
        }
        updated = (
            service.events()
            .patch(calendarId=self.calendar_id, eventId=event_id, body=patch_body)
            .execute()
        )

        record_write("patch", event_id, json.dumps(prior_state))
        logger.info(
            "Updated calendar class room",
            event_id=event_id,
            room=new_room,
            target_date=target_date,
        )
        return updated

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception(lambda e: not isinstance(e, LookupError)),
    )
    def create_holiday_event(self, reason: str, target_date: str) -> dict[str, Any]:
        service = self.auth.get_calendar_service()

        dt = datetime.strptime(target_date, "%Y-%m-%d")
        next_day = (dt + timedelta(days=1)).strftime("%Y-%m-%d")

        time_min = dt.isoformat() + "Z"
        time_max = (dt + timedelta(days=1)).isoformat() + "Z"

        existing = (
            service.events()
            .list(
                calendarId=self.calendar_id, timeMin=time_min, timeMax=time_max, singleEvents=True
            )
            .execute()
        )

        expected_summary = f"University Holiday: {reason}"
        for item in existing.get("items", []):
            if item.get("summary") == expected_summary:
                return item

        event_body = {
            "summary": expected_summary,
            "description": f"Official Holiday Circular: {reason}",
            "start": {"date": target_date},
            "end": {"date": next_day},
            "reminders": {"useDefault": False, "overrides": []},
            "transparency": "transparent",
        }

        created = service.events().insert(calendarId=self.calendar_id, body=event_body).execute()
        record_write(
            "insert",
            created["id"],
            json.dumps({"action": "delete", "source": "calendar"}),
        )
        logger.info("Created university holiday event", reason=reason, target_date=target_date)
        return created

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception(lambda e: not isinstance(e, LookupError)),
    )
    def cancel_class(
        self,
        course_name: str | None,
        course_code: str | None,
        target_date: str,
        period: str | None = None,
    ) -> dict[str, Any]:
        service = self.auth.get_calendar_service()
        matched_event = self._find_matching_event(
            service, course_name, course_code, target_date, period
        )

        current_summary = matched_event.get("summary", "")
        if current_summary.startswith("CANCELLED: "):
            return matched_event

        patch_body = {
            "summary": f"CANCELLED: {current_summary}",
            "extendedProperties": {"private": {"spark_override": "1"}},
        }
        prior_state = {"summary": current_summary}

        updated = (
            service.events()
            .patch(calendarId=self.calendar_id, eventId=matched_event["id"], body=patch_body)
            .execute()
        )

        record_write("patch", matched_event["id"], json.dumps(prior_state))
        return updated


calendar_sync = CalendarSync()
