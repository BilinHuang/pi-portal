"""WxBot Remote Control & Scheduled Task Hub standalone app page (Admin only)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException

from ...dependencies import CurrentIdentity

router = APIRouter(prefix="/api/wxbot-app", tags=["wxbot-scheduler"])


def render_page(service: Any, identity: CurrentIdentity) -> str:
    if not identity.is_admin:
        raise HTTPException(status_code=404, detail="Not Found")
    html = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    return html.replace("__SERVICE_NAME__", getattr(service, "name", "微信 Bot 后台"))
