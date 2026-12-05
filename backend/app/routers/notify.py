"""Notification Hub endpoints for local scripts and scheduled jobs."""
from __future__ import annotations

import hmac
import json
from datetime import timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from .. import config
from ..database import get_db
from ..dependencies import CurrentIdentity, get_current_identity
from ..models import NotificationLog
from ..schemas import NotifyRequest, NotifyResponse
from ..services.notify.hub import ATTEMPT_TIMEOUT, notify
from ..services.notify.providers import PROVIDERS

router = APIRouter(prefix="/api/v1/notify", tags=["notify"])


def valid_key(request: Request) -> bool:
    expected = config.NOTIFY_API_KEY.encode()
    if not expected:
        return False
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    candidates = [request.headers.get("x-notify-key", "")]
    if scheme.lower() == "bearer":
        candidates.append(token.strip())
    return any(hmac.compare_digest(key.encode(), expected) for key in candidates)


def require_key(request: Request):
    if not valid_key(request):
        raise HTTPException(status_code=401, detail="Invalid notification API key")


def require_log_access(request: Request, identity: CurrentIdentity = Depends(get_current_identity)):
    if not identity.is_admin:
        require_key(request)


async def get_http_client():
    async with httpx.AsyncClient(timeout=ATTEMPT_TIMEOUT) as client:
        yield client


@router.post("", response_model=NotifyResponse, dependencies=[Depends(require_key)])
async def send_notification(
    message: NotifyRequest, response: Response, db: Session = Depends(get_db),
    client: httpx.AsyncClient = Depends(get_http_client),
):
    result = await notify(db, message, client)
    if result.status == "failed":
        response.status_code = 503 if result.error == "no_configured_channels" else 502
    return result


@router.get("/logs", dependencies=[Depends(require_log_access)])
def notification_logs(
    page: int = Query(1, ge=1, le=2147483647), page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    query = db.query(NotificationLog)
    rows = (query.order_by(NotificationLog.id.desc())
            .offset((page - 1) * page_size).limit(page_size).all())
    return {
        "page": page, "page_size": page_size, "total": query.count(),
        "items": [{
            "id": row.id, "created_at": row.created_at.replace(tzinfo=timezone.utc),
            "source": row.source, "level": row.level, "title": row.title, "body": row.body,
            "dedup_key": row.dedup_key, "status": row.status,
            "channels_requested": json.loads(row.channels_requested),
            "delivery_results": json.loads(row.delivery_results),
        } for row in rows],
    }


@router.get("/health")
def notification_health():
    return {"channels": [name for name, provider in PROVIDERS.items() if provider.is_configured()]}
