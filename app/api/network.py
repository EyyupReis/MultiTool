"""Network route endpoints: ``GET /api/network`` and ``POST /api/network/refresh``.

The route (system proxy / VPN client / direct / offline) is detected automatically by
:mod:`app.network`; these endpoints only report it. Detection may take a few seconds,
so it always runs in the threadpool, never on the event loop.
"""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.concurrency import run_in_threadpool

from .. import network

router = APIRouter()


@router.get('/api/network')
async def get_network():
    """``{"mode": "proxy|direct|offline", "label": ..., "proxy": ..., "checked_at": ...}``."""
    route = await run_in_threadpool(network.get_route)
    return route.public()


@router.post('/api/network/refresh')
async def refresh_network():
    """Forget the cached route and detect it again now."""
    route = await run_in_threadpool(network.refresh)
    return route.public()
