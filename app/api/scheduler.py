"""Scheduler endpoints: ``GET /api/scheduler`` and ``POST /api/scheduler/cancel-action``.

The schedule itself lives in ``settings.scheduler`` (``PUT /api/settings``).
"""
from __future__ import annotations

from fastapi import APIRouter, Request

router = APIRouter()


@router.get('/api/scheduler')
async def scheduler_status(request: Request):
    """``{"queue_running", "next_start", "next_stop", "pending_action"}``."""
    return request.app.state.scheduler.status()


@router.post('/api/scheduler/cancel-action')
async def cancel_action(request: Request):
    """Cancel a pending sleep / shutdown countdown → ``{"cancelled": bool}``."""
    return request.app.state.scheduler.cancel_action()
