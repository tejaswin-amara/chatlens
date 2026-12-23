"""Regression tests for CAM-121 & CAM-15 infrastructure and deployment hardening."""

import json
import re
import shutil
from pathlib import Path

import pytest
import yaml

import scripts.verify_deployment as vd

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_compose_fail_closed_postgres_and_valkey_auth() -> None:
    """compose.yaml must require POSTGRES_PASSWORD and use authenticated pinned Valkey 8."""
    compose_text = (PROJECT_ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert "POSTGRES_PASSWORD:-postgres" not in compose_text
    assert compose_text.count("${POSTGRES_PASSWORD:?POSTGRES_PASSWORD must be set}") >= 4

    data = yaml.safe_load(compose_text)
    services = data["services"]

    redis_svc = services["redis"]
    expected_valkey_image = (
        "valkey/valkey:8-alpine@sha256:"
        "082126f460d612af52b7266ca1b20e87"  # pragma: allowlist secret
        "0a2f03487c680fabd1d6c053f6d2d6b1"  # pragma: allowlist secret
    )
    assert redis_svc["image"] == expected_valkey_image
    assert redis_svc["command"] == [
        "valkey-server",
        "--appendonly",
        "yes",
        "--requirepass",
        "${REDIS_PASSWORD:?REDIS_PASSWORD must be set}",
    ]
    assert (
        redis_svc["environment"]["REDIS_PASSWORD"]
        == "${REDIS_PASSWORD:?REDIS_PASSWORD must be set}"
    )

    hc_cmd = " ".join(redis_svc["healthcheck"]["test"])
    assert "REDISCLI_AUTH" in hc_cmd
    assert "valkey-cli" in hc_cmd
    assert "--requirepass" not in hc_cmd
    assert " -a " not in hc_cmd

    expected_redis_url = "redis://:${REDIS_PASSWORD:?REDIS_PASSWORD must be set}@redis:6379/0"
    for svc_name in ("chatlens-backend", "chatlens-celery"):
        env = services[svc_name]["environment"]
        assert env["REDIS_URL"] == expected_redis_url
        assert env["CELERY_BROKER_URL"] == expected_redis_url
        assert env["CELERY_RESULT_BACKEND"] == expected_redis_url


def test_verify_deployment_detects_insecure_postgres_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """verify_deployment.check_compose_file catches POSTGRES_PASSWORD:-postgres fallback."""
    monkeypatch.setattr(vd, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(shutil, "which", lambda _x: None)

    orig = (PROJECT_ROOT / "compose.yaml").read_text(encoding="utf-8")
    tampered = orig.replace(
        "${POSTGRES_PASSWORD:?POSTGRES_PASSWORD must be set}", "${POSTGRES_PASSWORD:-postgres}", 1
    )
    (tmp_path / "compose.yaml").write_text(tampered, encoding="utf-8")

    errors = vd.check_compose_file()
    assert any("POSTGRES_PASSWORD:-postgres" in err for err in errors)


def test_verify_deployment_detects_unpinned_redis_or_missing_requirepass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """verify_deployment.check_compose_file catches EOL redis:7 image and missing --requirepass."""
    monkeypatch.setattr(vd, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(shutil, "which", lambda _x: None)

    data = yaml.safe_load((PROJECT_ROOT / "compose.yaml").read_text(encoding="utf-8"))
    data["services"]["redis"]["image"] = "redis:7-alpine"
    data["services"]["redis"]["command"] = ["redis-server", "--appendonly", "yes"]
    (tmp_path / "compose.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")

    errors = vd.check_compose_file()
    assert any("valkey/valkey:8-alpine@sha256:" in err for err in errors)
    assert any("--requirepass" in err for err in errors)


def test_verify_deployment_checks_redis_password_masking(tmp_path: Path) -> None:
    """verify_deployment.check_env_template requires REDIS_PASSWORD to be masked."""
    orig = (PROJECT_ROOT / ".env.production.example").read_text(encoding="utf-8")
    unmasked = re.sub(
        r"^REDIS_PASSWORD=.*$",
        "REDIS_PASSWORD=unmasked_valkey_secret",
        orig,
        flags=re.MULTILINE,
    )
    env_file = tmp_path / ".env.production.example"
    env_file.write_text(unmasked, encoding="utf-8")

    errors = vd.check_env_template(env_file)
    assert any("REDIS_PASSWORD" in err and "masked" in err for err in errors)


def test_storage_rules_enforces_content_type_allowlist() -> None:
    """storage.rules must restrict create/update uploads to approved backup MIME types."""
    rules_text = (PROJECT_ROOT / "storage.rules").read_text(encoding="utf-8")
    assert (
        "request.resource.contentType.matches("
        "'text/plain|application/json|application/zip|application/x-zip-compressed')"
    ) in rules_text


def test_caddyfile_matches_firebase_security_headers() -> None:
    """Caddyfile must include HSTS and the same Content-Security-Policy as firebase.json."""
    caddy_text = (PROJECT_ROOT / "Caddyfile").read_text(encoding="utf-8")
    firebase_cfg = json.loads((PROJECT_ROOT / "firebase.json").read_text(encoding="utf-8"))

    catch_all_headers = next(
        entry["headers"] for entry in firebase_cfg["hosting"]["headers"] if entry["source"] == "**"
    )
    firebase_map = {h["key"]: h["value"] for h in catch_all_headers}

    assert f'Strict-Transport-Security "{firebase_map["Strict-Transport-Security"]}"' in caddy_text
    assert f'Content-Security-Policy "{firebase_map["Content-Security-Policy"]}"' in caddy_text
