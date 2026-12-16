"""System diagnostics and remediation routes."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

try:
    from ..database import get_db
    from ..diagnostics import (
        SUPPORTED_REMEDIATIONS,
        DiagnosticRunRequest,
        DiagnosticsService,
        RemediationRequest,
    )
    from ..firebase_auth import require_current_user
except ImportError:
    from database import get_db  # type: ignore[no-redef]
    from diagnostics import (  # type: ignore[no-redef]
        SUPPORTED_REMEDIATIONS,
        DiagnosticRunRequest,
        DiagnosticsService,
        RemediationRequest,
    )
    from firebase_auth import require_current_user  # type: ignore[no-redef]

router = APIRouter(tags=["diagnostics"])


@router.get("/api/diagnostics/status")
async def api_diagnostics_status(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[dict[str, Any] | None, Depends(require_current_user)],
):
    """Retrieve system health status summary across all core subsystems."""
    service = DiagnosticsService()
    return await service.get_system_status(db=db)


@router.post("/api/diagnostics/run")
async def api_diagnostics_run(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[dict[str, Any] | None, Depends(require_current_user)],
    req: DiagnosticRunRequest | None = None,
):
    """Execute full two-tier diagnostic evaluation and root-cause analysis."""
    run_req = req or DiagnosticRunRequest()
    service = DiagnosticsService()
    return await service.run_diagnostics(
        session=db,
        use_ai=run_req.use_ai,
        deep_consistency=run_req.deep_consistency,
    )


@router.post("/api/diagnostics/remediate")
async def api_diagnostics_remediate(
    req: RemediationRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[dict[str, Any] | None, Depends(require_current_user)],
):
    """Execute an approved, safe, and idempotent remediation action."""
    if req.action not in SUPPORTED_REMEDIATIONS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Unsupported remediation action: '{req.action}'. Supported actions: "
                f"{sorted(SUPPORTED_REMEDIATIONS)}"
            ),
        )
    service = DiagnosticsService()
    try:
        return await service.execute_remediation(
            action=req.action,
            params=req.parameters,
            db=db,
            dry_run=req.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/diagnostics/consistency")
async def api_diagnostics_consistency(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[dict[str, Any] | None, Depends(require_current_user)],
):
    """Deep structural data consistency report across SPARK SQLite and ChatLens DB."""
    service = DiagnosticsService()
    return await service.verify_consistency(db=db)
