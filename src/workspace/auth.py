"""Google OAuth / Service Account credential resolver and API service factory."""

import base64
import json
from typing import Any

from google.oauth2.credentials import Credentials
from google.oauth2.service_account import Credentials as ServiceAccountCredentials
from googleapiclient.discovery import Resource, build

from src.config import settings
from src.utils.logging import get_logger

logger = get_logger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/tasks",
    "https://www.googleapis.com/auth/spreadsheets",
]


class GoogleWorkspaceAuth:
    def __init__(self, b64_creds: str | None = None) -> None:
        self.b64_creds = b64_creds or settings.google_credentials_base64
        self._creds: Any | None = None

    def get_credentials(self) -> Any:
        if self._creds:
            return self._creds

        if not self.b64_creds:
            raise ValueError("GOOGLE_CREDENTIALS_BASE64 environment variable is not set.")

        try:
            decoded = base64.b64decode(
                self.b64_creds.get_secret_value()
                if hasattr(self.b64_creds, "get_secret_value")
                else self.b64_creds
            ).decode("utf-8")
            cred_dict = json.loads(decoded)
        except Exception as e:
            raise ValueError(f"Failed to decode GOOGLE_CREDENTIALS_BASE64 JSON: {e}") from e

        if cred_dict.get("type") == "service_account":
            self._creds = ServiceAccountCredentials.from_service_account_info(
                cred_dict, scopes=SCOPES
            )
        else:
            self._creds = Credentials.from_authorized_user_info(cred_dict, scopes=SCOPES)

        return self._creds

    def _build_service(self, service_name: str, version: str) -> Resource:
        creds = self.get_credentials()
        try:
            import google_auth_httplib2  # type: ignore[import-untyped]
            import httplib2  # type: ignore[import-untyped]

            authed_http = google_auth_httplib2.AuthorizedHttp(creds, http=httplib2.Http(timeout=15))
            return build(service_name, version, http=authed_http, cache_discovery=False)
        except ImportError:
            return build(service_name, version, credentials=creds, cache_discovery=False)

    def get_calendar_service(self) -> Resource:
        return self._build_service("calendar", "v3")

    def get_tasks_service(self) -> Resource:
        return self._build_service("tasks", "v1")

    def get_sheets_service(self) -> Resource:
        return self._build_service("sheets", "v4")


workspace_auth = GoogleWorkspaceAuth()
