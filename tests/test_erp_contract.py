"""Contract parity tests validating chatlens ERP scrapers against shared v1 schemas & fixtures."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest

from src.erp.client import KLUERPClient
from src.erp.scrapers import (
    parse_attendance_records,
    parse_marks_records,
    parse_timetable_records,
)

CONTRACT_DIR = Path(__file__).resolve().parent / "contracts" / "erp"

COMPONENT_META: dict[str, tuple[str, float]] = {
    "L": ("Lecture", 1.0),
    "P": ("Practical", 0.5),
    "S": ("Skilling", 0.25),
    "T": ("Tutorial", 0.25),
    "V": ("VAC", 0.25),
    "A": ("Audit", 0.25),
    "AGG": ("Aggregate", 1.0),
}

_CODE_SUFFIX_RE = re.compile(r"-(L|P|S|T|V|A)$", re.IGNORECASE)
_CSRF_RE = re.compile(r'name=["\']_csrf["\'][^>]*value=["\']([^"\']+)["\']')
_CAPTCHA_IMG_RE = re.compile(r'id=["\']loginFormCaptcha-image["\'][^>]*src=["\']([^"\']+)["\']')


def _load_fixture(name: str) -> str:
    return (CONTRACT_DIR / name).read_text(encoding="utf-8")


def _load_schema(name: str) -> dict[str, Any]:
    return json.loads((CONTRACT_DIR / name).read_text(encoding="utf-8"))


def _resolve_ref(root: dict[str, Any], ref: str) -> dict[str, Any]:
    assert ref.startswith("#/"), f"Unsupported $ref: {ref}"
    node: Any = root
    for part in ref[2:].split("/"):
        node = node[part]
    assert isinstance(node, dict)
    return node


def _is_json_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_json_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _validate_schema(
    value: Any,
    schema: dict[str, Any],
    root: dict[str, Any] | None = None,
    path: str = "$",
) -> list[str]:
    """Lightweight stdlib Draft 2020-12 validator for the contract schema keywords."""
    root_schema = schema if root is None else root
    if "$ref" in schema:
        target = _resolve_ref(root_schema, schema["$ref"])
        return _validate_schema(value, target, root_schema, path)

    errors: list[str] = []

    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: expected const {schema['const']!r}, got {value!r}")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not in enum {schema['enum']!r}")

    expected_type = schema.get("type")
    if expected_type == "object":
        if not isinstance(value, dict):
            return [f"{path}: expected object, got {type(value).__name__}"]
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}.{key}: missing required property")
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in props:
                    errors.append(f"{path}.{key}: unexpected additional property")
        for key, prop_schema in props.items():
            if key in value:
                errors.extend(
                    _validate_schema(value[key], prop_schema, root_schema, f"{path}.{key}")
                )
    elif expected_type == "array":
        if not isinstance(value, list):
            return [f"{path}: expected array, got {type(value).__name__}"]
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: expected at least {schema['minItems']} items")
        if schema.get("uniqueItems"):
            encoded = [json.dumps(item, sort_keys=True) for item in value]
            if len(encoded) != len(set(encoded)):
                errors.append(f"{path}: items must be unique")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(value):
                errors.extend(_validate_schema(item, item_schema, root_schema, f"{path}[{idx}]"))
    elif expected_type == "string":
        if not isinstance(value, str):
            return [f"{path}: expected string, got {type(value).__name__}"]
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: length {len(value)} < minLength {schema['minLength']}")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append(f"{path}: {value!r} does not match pattern {schema['pattern']!r}")
    elif expected_type == "integer":
        if not _is_json_integer(value):
            return [f"{path}: expected integer, got {type(value).__name__}"]
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: {value} < minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: {value} > maximum {schema['maximum']}")
    elif expected_type == "number":
        if not _is_json_number(value):
            return [f"{path}: expected number, got {type(value).__name__}"]
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: {value} < minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: {value} > maximum {schema['maximum']}")
    elif expected_type == "boolean" and not isinstance(value, bool):
        return [f"{path}: expected boolean, got {type(value).__name__}"]

    return errors


def _status_for_percentage(pct: float) -> str:
    if pct < 75.0:
        return "CRITICAL"
    if pct < 85.0:
        return "WARNING"
    return "SAFE"


def _normalize_attendance_contract(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Group chatlens component attendance rows into the shared v1 LTPS contract."""
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        raw_code = str(row["course_code"]).strip().upper()
        suffix_match = _CODE_SUFFIX_RE.search(raw_code)
        base_code = _CODE_SUFFIX_RE.sub("", raw_code)
        comp_code = str(row.get("ltps") or "").strip().upper()
        if comp_code not in COMPONENT_META:
            comp_code = suffix_match.group(1).upper() if suffix_match else "AGG"
        comp_name, comp_weight = COMPONENT_META[comp_code]

        course = grouped.setdefault(
            base_code,
            {
                "courseCode": base_code,
                "courseTitle": str(row["course_name"]).strip().upper(),
                "totalAttended": 0,
                "totalConducted": 0,
                "overallPercentage": 0.0,
                "status": "SAFE",
                "components": [],
            },
        )
        conducted = int(row["conducted"])
        attended = int(row["attended"])
        course["totalAttended"] += attended
        course["totalConducted"] += conducted

        component: dict[str, Any] = {
            "name": comp_name,
            "code": comp_code,
            "weight": comp_weight,
            "attended": attended,
            "conducted": conducted,
            "absent": int(row["absent"]),
            "percentage": float(row["percentage"]),
            "safeBunks85": int(row["safe_bunks_85"]),
            "safeBunks75": int(row["safe_bunks_75"]),
            "recoveryNeeded85": int(row["recovery_needed"]),
            "recoveryNeeded75": int(row["recovery_needed_75"]),
            "status": str(row["status"]),
        }
        if row.get("section"):
            component["section"] = str(row["section"]).strip()
        course["components"].append(component)

    courses: list[dict[str, Any]] = []
    for course in grouped.values():
        total_weight = sum(c["weight"] for c in course["components"])
        weighted_sum = sum(c["percentage"] * c["weight"] for c in course["components"])
        overall = round(weighted_sum / total_weight, 2) if total_weight > 0 else 0.0
        course["overallPercentage"] = overall
        course["status"] = _status_for_percentage(overall)
        courses.append(course)

    return {
        "contractVersion": "1.0",
        "source": "newerp.kluniversity.in",
        "courses": courses,
    }


def _normalize_timetable_contract(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Normalize chatlens timetable rows into the shared v1 contract with Period 6 lunch."""
    days_map: dict[str, list[dict[str, Any]]] = {}
    periods_seen: set[int] = {6}

    for row in rows:
        day = str(row["day"]).strip()
        period = int(row["period"])
        periods_seen.add(period)
        slot: dict[str, Any] = {
            "period": period,
            "isLunch": False,
            "courseCode": str(row["course_code"]),
            "room": str(row.get("room", "")),
            "raw": str(row["raw"]),
        }
        if row.get("component"):
            slot["component"] = str(row["component"])
        if row.get("section"):
            slot["section"] = str(row["section"])
        days_map.setdefault(day, []).append(slot)

    days: list[dict[str, Any]] = []
    for day, slots in days_map.items():
        if not any(s["period"] == 6 for s in slots):
            slots.append(
                {
                    "period": 6,
                    "isLunch": True,
                    "courseCode": "LUNCH BREAK",
                    "room": "",
                    "raw": "LUNCH BREAK",
                }
            )
        slots.sort(key=lambda s: s["period"])
        days.append({"day": day, "slots": slots})

    return {
        "contractVersion": "1.0",
        "source": "newerp.kluniversity.in",
        "layout": "matrix_days_rows",
        "lunchPeriod": 6,
        "periodsPresent": sorted(periods_seen),
        "days": days,
    }


def test_contract_files_present() -> None:
    expected = {
        "attendance.v1.schema.json",
        "timetable.v1.schema.json",
        "login.html",
        "attendance-ltps.html",
        "timetable-t05.html",
        "marks.html",
        "session-expired.html",
        "rate-limited.html",
    }
    assert expected.issubset({p.name for p in CONTRACT_DIR.iterdir()})


def test_attendance_ltps_contract_parity() -> None:
    html = _load_fixture("attendance-ltps.html")
    schema = _load_schema("attendance.v1.schema.json")
    raw_rows = parse_attendance_records(
        html,
        ref_date=date(2026, 12, 23),
        last_instruction_day=date(2026, 12, 23),
    )
    assert len(raw_rows) == 6

    payload = _normalize_attendance_contract(raw_rows)
    assert _validate_schema(payload, schema) == []

    by_code = {c["courseCode"]: c for c in payload["courses"]}
    assert list(by_code) == ["25CS1001E", "25CS1002E", "25CS1003E"]

    c1 = by_code["25CS1001E"]
    assert (c1["totalAttended"], c1["totalConducted"]) == (34, 38)
    assert c1["overallPercentage"] == pytest.approx(88.57)
    assert c1["status"] == "SAFE"
    assert [comp["code"] for comp in c1["components"]] == ["L", "P", "S"]
    assert c1["components"][0]["recoveryNeeded85"] == 7
    assert c1["components"][0]["safeBunks75"] == 1

    c2 = by_code["25CS1002E"]
    assert (c2["totalAttended"], c2["totalConducted"]) == (22, 28)
    assert c2["overallPercentage"] == pytest.approx(79.0)
    assert c2["status"] == "WARNING"

    c3 = by_code["25CS1003E"]
    assert (c3["totalAttended"], c3["totalConducted"]) == (14, 20)
    assert c3["overallPercentage"] == pytest.approx(70.0)
    assert c3["status"] == "CRITICAL"


def test_timetable_t05_contract_parity_and_lunch_invariant() -> None:
    html = _load_fixture("timetable-t05.html")
    schema = _load_schema("timetable.v1.schema.json")
    raw_rows = parse_timetable_records(html)
    assert len(raw_rows) == 11

    payload = _normalize_timetable_contract(raw_rows)
    assert _validate_schema(payload, schema) == []
    assert payload["lunchPeriod"] == 6
    assert 6 in payload["periodsPresent"]

    by_day = {d["day"]: {s["period"]: s for s in d["slots"]} for d in payload["days"]}
    assert set(by_day) == {"Monday", "Tuesday"}

    for day in ("Monday", "Tuesday"):
        lunch = by_day[day][6]
        assert lunch["isLunch"] is True
        assert lunch["courseCode"] == "LUNCH BREAK"
        assert lunch["room"] == ""

    assert by_day["Monday"][1]["courseCode"] == "25CS1001E"
    assert by_day["Monday"][1]["component"] == "L"
    assert by_day["Monday"][1]["section"] == "S-10"
    assert by_day["Monday"][1]["room"] == "B101"
    assert by_day["Monday"][7]["component"] == "V"
    assert by_day["Monday"][8]["component"] == "A"


def test_marks_contract_parity() -> None:
    rows = parse_marks_records(_load_fixture("marks.html"))
    assert len(rows) == 4
    assert rows[0] == {
        "course_code": "25CS1001E",
        "course_name": "Algorithms And Complexity",
        "component": "In-Sem-1",
        "max_marks": 30.0,
        "secured_marks": 24.5,
        "percentage": 81.67,
    }
    assert rows[1]["percentage"] == pytest.approx(90.0)
    assert rows[2]["percentage"] == pytest.approx(70.0)
    assert rows[3]["percentage"] == pytest.approx(78.0)


def test_login_and_expiry_and_rate_limit_signals() -> None:
    login_html = _load_fixture("login.html")
    csrf_m = _CSRF_RE.search(login_html)
    captcha_m = _CAPTCHA_IMG_RE.search(login_html)
    assert csrf_m is not None
    assert csrf_m.group(1) == "SYNTHETIC_CSRF_TOKEN_0000000001"
    assert captcha_m is not None
    assert captcha_m.group(1).replace("&amp;", "&") == "/index.php?r=site%2Fcaptcha&v=synthetic01"
    assert 'name="LoginForm[username]"' in login_html
    assert 'name="LoginForm[password]"' in login_html
    assert 'name="LoginForm[captcha]"' in login_html

    client = KLUERPClient(username="2400000001", password="synthetic-password")
    expired_html = _load_fixture("session-expired.html")
    expired_res = httpx.Response(
        200,
        text=expired_html,
        request=httpx.Request("GET", "https://newerp.kluniversity.in/index.php?r=site%2Findex"),
    )
    assert client._is_session_expired(expired_res) is True

    rate_html = _load_fixture("rate-limited.html").lower()
    assert "too many requests" in rate_html
    assert "please try again in one minute" in rate_html


def test_schema_validator_rejects_invalid_payloads() -> None:
    att_schema = _load_schema("attendance.v1.schema.json")
    tt_schema = _load_schema("timetable.v1.schema.json")
    assert _validate_schema({"contractVersion": "2.0", "source": "x", "courses": []}, att_schema)
    assert _validate_schema(
        {
            "contractVersion": "1.0",
            "source": "newerp.kluniversity.in",
            "layout": "matrix_days_rows",
            "lunchPeriod": 5,
            "periodsPresent": [1],
            "days": [],
        },
        tt_schema,
    )
