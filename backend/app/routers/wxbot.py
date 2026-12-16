"""Proxy endpoints for Windows WeChat Bot (wxbot) status and remote pause/resume."""
from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..services.wxbot import (
    WXBOT_TIMEOUT_SECONDS,
    fetch_wxbot_status,
    require_bot_or_admin,
    toggle_wxbot,
)

router = APIRouter(prefix="/api/wxbot", tags=["wxbot"])


class WxBotToggleRequest(BaseModel):
    enabled: bool


async def get_http_client():
    async with httpx.AsyncClient(timeout=WXBOT_TIMEOUT_SECONDS) as client:
        yield client


@router.get("/status", dependencies=[Depends(require_bot_or_admin)])
async def wxbot_status(client: httpx.AsyncClient = Depends(get_http_client)):
    """Proxy GET {WIN_BOT_URL}/status (3s timeout); returns {"online": false} on failure."""
    return await fetch_wxbot_status(client)


@router.post("/toggle", dependencies=[Depends(require_bot_or_admin)])
async def wxbot_toggle(
    payload: WxBotToggleRequest,
    client: httpx.AsyncClient = Depends(get_http_client),
):
    """Forward pause/resume toggle to {WIN_BOT_URL}/control (3s timeout)."""
    ok, result = await toggle_wxbot(payload.enabled, client)
    if not ok:
        raise HTTPException(status_code=503, detail=result.get("detail", "WxBot offline"))
    return result
