"""Empirical Challenger Test Suite for Milestone 2.

Covers:
1. Motion Accessibility & reduced-motion compliance via scripts/scan_motion.py.
2. Container digest pinning and GitHub Actions supply-chain pinning.
3. Behavioral verification of IST clock resolution in academic_calendar and ERP pacing.
"""

from __future__ import annotations

import asyncio
import re
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import SecretStr

from scripts.scan_motion import scan_motion
from src.academic_calendar import get_milestone_date, load_calendar
from src.config import settings
from src.erp.sync import AcademicERPSyncAgent
from src.utils import clock

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestMotionAccessibilityA005:
    """Empirical verification of Motion Accessibility via scripts.scan_motion."""

    def test_scan_motion_detects_missing_reduced_motion(self, tmp_path: Path) -> None:
        """Oracle test: scan_motion flags globals.css lacking prefers-reduced-motion."""
        css_dir = tmp_path / "src" / "app"
        css_dir.mkdir(parents=True)
        (css_dir / "globals.css").write_text(
            "@keyframes pulse { 0% { opacity: 0.4; } 100% { opacity: 1; } }\n",
            encoding="utf-8",
        )
        violations = scan_motion(tmp_path)
        assert any("prefers-reduced-motion: reduce" in v for v in violations)

    def test_scan_motion_detects_layout_thrashing_keyframes(self, tmp_path: Path) -> None:
        """Oracle test: scan_motion flags layout-thrashing properties inside @keyframes."""
        css_dir = tmp_path / "src" / "app"
        css_dir.mkdir(parents=True)
        (css_dir / "globals.css").write_text(
            "@media (prefers-reduced-motion: reduce) {}\n"
            "@keyframes slide { from { top: 0px; } to { top: 20px; } }\n",
            encoding="utf-8",
        )
        violations = scan_motion(tmp_path)
        assert any("layout-thrashing property 'top'" in v for v in violations)

    def test_scan_motion_clears_on_compositor_safe_css(self, tmp_path: Path) -> None:
        """Oracle test: scan_motion clears when reduced-motion and compositor-safe props exist."""
        css_dir = tmp_path / "src" / "app"
        css_dir.mkdir(parents=True)
        (css_dir / "globals.css").write_text(
            "@media (prefers-reduced-motion: reduce) { .anim { animation: none; } }\n"
            "@keyframes fade { from { opacity: 0; transform: translateY(4px); } "
            "to { opacity: 1; transform: translateY(0); } }\n",
            encoding="utf-8",
        )
        assert scan_motion(tmp_path) == []

    def test_scan_motion_frontend_passes(self) -> None:
        """Verify chatlens-v2/frontend globals.css passes scan_motion cleanly."""
        frontend_dir = REPO_ROOT / "chatlens-v2" / "frontend"
        assert scan_motion(frontend_dir) == []


class TestContainerPinningAndSupplyChain:
    """Empirical verification of Dockerfile digests and CI workflow supply-chain pinning."""

    def test_dockerfile_multi_stage_and_uv_digest(self) -> None:
        """Verify kind-faraday Dockerfile pins uv and base images via valid sha256 digests."""
        df_path = REPO_ROOT / "Dockerfile"
        assert df_path.exists()
        content = df_path.read_text(encoding="utf-8")

        uv_pin_line = (
            "COPY --from=ghcr.io/astral-sh/uv:0.5.21@"
            "sha256:87d729f94c87d0aade077260d07d899848f027b7ef37e734dca711c7ceffd3cf /uv /uvx /bin/"
        )
        assert uv_pin_line in content, "Missing pinned COPY line for uv in Dockerfile"

        py_digest = "5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b"
        assert f"FROM python:3.12-slim@sha256:{py_digest} AS builder" in content
        assert f"FROM python:3.12-slim@sha256:{py_digest} AS runtime" in content

        for line in content.splitlines():
            if line.strip().startswith("FROM "):
                assert "@sha256:" in line, f"Unpinned FROM image in Dockerfile: {line}"

    def test_ci_workflow_pins_actions_and_checksums(self) -> None:
        """Verify .github/workflows/ci.yml pins actions to 40-hex SHAs and verifies tarballs."""
        import yaml

        ci_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
        workflow = yaml.safe_load(ci_path.read_text(encoding="utf-8"))
        jobs = workflow.get("jobs", {})
        assert jobs, "Expected jobs in .github/workflows/ci.yml"

        uses_refs: list[str] = []
        run_scripts: list[str] = []
        for job in jobs.values():
            for step in job.get("steps", []):
                if "uses" in step:
                    uses_refs.append(step["uses"])
                if "run" in step:
                    run_scripts.append(step["run"])

        assert uses_refs, "Expected GitHub Actions uses: declarations in ci.yml"
        for ref in uses_refs:
            assert "@" in ref, f"Missing version/SHA in uses: {ref}"
            sha = ref.split("@", 1)[1]
            assert re.fullmatch(r"[0-9a-f]{40}", sha), f"Action not pinned to 40-char SHA: {ref}"

        security_runs = "\n".join(
            step.get("run", "")
            for step in jobs.get("security", {}).get("steps", [])
            if "run" in step
        )
        assert "raw.githubusercontent.com/rhysd/actionlint/main" not in security_runs
        assert "sha256sum -c" in security_runs
        assert "zizmor==" in security_runs


class TestInvariantsPreservation:
    """Behavioral verification of Invariant 5 (IST timezone) and ERP pacing."""

    def test_academic_calendar_uses_clock_today_ist(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Verify get_milestone_date resolves relative to clock.today_ist()."""
        cal = load_calendar()
        assert cal is not None

        # During T04 (Sep 2026), fee deadline resolves to T04 fee (2026-09-26)
        monkeypatch.setattr(clock, "today_ist", lambda: date(2026, 9, 1))
        assert get_milestone_date(cal, "fee", None) == date(2026, 9, 26)

        # During T05 (Nov 2026), fee deadline resolves to T05 fee (2027-01-09)
        monkeypatch.setattr(clock, "today_ist", lambda: date(2026, 11, 15))
        assert get_milestone_date(cal, "fee", None) == date(2027, 1, 9)

    @pytest.mark.asyncio
    async def test_erp_sync_enforces_inter_request_pacing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Verify AcademicERPSyncAgent.sync_once awaits 0.4s pacing between sequential scrapes."""
        monkeypatch.setattr(settings, "erp_username", "test_user")
        monkeypatch.setattr(settings, "erp_password", SecretStr("test_pass"))

        sleep_calls: list[float] = []

        async def fake_sleep(delay: float) -> None:
            sleep_calls.append(delay)

        with (
            patch("src.erp.sync.klu_erp.get_attendance", new=AsyncMock(return_value=[])),
            patch("src.erp.sync.klu_erp.get_marks", new=AsyncMock(return_value=[])),
            patch("src.erp.sync.klu_erp.get_exam_seating", new=AsyncMock(return_value=[])),
            patch.object(asyncio, "sleep", side_effect=fake_sleep),
        ):
            agent = AcademicERPSyncAgent()
            await agent.sync_once(send_alerts=False)

        assert sleep_calls.count(0.4) >= 2, f"Expected >=2 0.4s pacing sleeps, got {sleep_calls}"
