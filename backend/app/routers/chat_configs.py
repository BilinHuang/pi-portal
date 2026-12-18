"""Bidirectional chat-config sync endpoints (/api/chat-configs & /api/wxbot/chats)."""
from __future__ import annotations

from typing import Any, Dict, Literal, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..database import get_db
from ..services.chat_configs import (
    ENTHUSIASM_TIERS,
    PERSONA_PRESETS,
    apply_defaults_update,
    apply_room_update,
    build_pull_payload,
    get_effective_defaults,
    get_or_create_meta,
    list_merged_chats,
)
from ..services.wxbot import (
    WXBOT_TIMEOUT_SECONDS,
    fetch_wxbot_chats,
    fetch_wxbot_memories,
    fetch_wxbot_style_cards,
    mutate_wxbot_style_card,
    push_wxbot_chat_configs,
    require_bot_or_admin,
    update_wxbot_memory,
)

router = APIRouter(tags=["wxbot-chat-configs"])


class ChatConfigSyncRequest(BaseModel):
    mode: Literal["replace", "pull"] = "replace"


async def get_http_client():
    async with httpx.AsyncClient(timeout=WXBOT_TIMEOUT_SECONDS) as client:
        yield client


@router.get("/api/chat-configs", dependencies=[Depends(require_bot_or_admin)])
def pull_chat_configs(
    since_version: Optional[int] = Query(default=None, ge=0),
    db: Session = Depends(get_db),
):
    """Return full chat configs for wxbot pull sync, or 304 Not Modified if unchanged."""
    payload = build_pull_payload(db)
    if since_version is not None and payload["version"] <= since_version:
        return Response(status_code=304)
    return payload


@router.post("/api/chat-configs", dependencies=[Depends(require_bot_or_admin)])
async def upsert_chat_configs(
    body: Dict[str, Any],
    db: Session = Depends(get_db),
    client: httpx.AsyncClient = Depends(get_http_client),
):
    """Receive WeChat /command write-back or Web UI config save, persist to SQLite, and push to Windows."""
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Request body must be a JSON object")

    source = str(body.get("source") or "").strip()
    is_wechat_cmd = source == "wechat_cmd"

    # Branch 1: Global defaults update (when room_id is absent and defaults dict is provided)
    if not body.get("room_id") and isinstance(body.get("defaults"), dict):
        try:
            version, updated_defaults, push_payload = apply_defaults_update(db, body["defaults"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        pushed = False
        push_detail = "skipped_wechat_cmd"
        if not is_wechat_cmd:
            pushed, push_res = await push_wxbot_chat_configs(push_payload, client)
            push_detail = "ok" if pushed else str(push_res.get("detail") or "offline")

        return {
            "ok": True,
            "version": version,
            "defaults": updated_defaults,
            "pushed": pushed,
            "push_detail": push_detail,
        }

    # Branch 2: Single-room partial update or reset
    room_id = str(body.get("room_id") or "").strip()
    if not room_id:
        raise HTTPException(status_code=400, detail="room_id is required")

    reset = bool(body.get("reset", False))
    chat_type = str(body.get("chat_type") or "").strip()

    try:
        version, effective, push_payload = apply_room_update(
            db,
            room_id,
            body,
            reset=reset,
            chat_type=chat_type,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if is_wechat_cmd:
        # Loop prevention: never push back to Windows when the change originated from WeChat /cmd.
        return {
            "ok": True,
            "version": version,
            "room_id": room_id,
        }

    # Pi Push: asynchronously push to Windows :8765; silently ignore if Windows is offline.
    pushed, push_res = await push_wxbot_chat_configs(push_payload, client)
    return {
        "ok": True,
        "version": version,
        "room_id": room_id,
        "reset": reset,
        "effective_config": effective,
        "pushed": pushed,
        "push_detail": "ok" if pushed else str(push_res.get("detail") or "offline"),
    }


@router.get("/api/wxbot/chats", dependencies=[Depends(require_bot_or_admin)])
async def list_wxbot_chats(
    db: Session = Depends(get_db),
    client: httpx.AsyncClient = Depends(get_http_client),
):
    """List merged chats from live Windows wxbot (/chats), Pi SQLite overrides, and scheduled tasks."""
    meta = get_or_create_meta(db)
    defaults = get_effective_defaults(meta)
    wxbot_online, live_data = await fetch_wxbot_chats(client)
    live_chats = live_data.get("chats") if wxbot_online and isinstance(live_data.get("chats"), list) else []
    wxbot_version = live_data.get("version") if wxbot_online else None

    chats = list_merged_chats(db, live_chats=live_chats)
    return {
        "ok": True,
        "version": int(meta.version),
        "wxbot_online": wxbot_online,
        "wxbot_version": wxbot_version,
        "defaults": defaults,
        "presets": PERSONA_PRESETS,
        "enthusiasm_tiers": ENTHUSIASM_TIERS,
        "chats": chats,
    }


@router.post("/api/wxbot/chat-configs/sync", dependencies=[Depends(require_bot_or_admin)])
async def sync_wxbot_chat_configs(
    payload: ChatConfigSyncRequest,
    db: Session = Depends(get_db),
    client: httpx.AsyncClient = Depends(get_http_client),
):
    """Manually trigger full replace push or reverse pull on Windows wxbot."""
    full = build_pull_payload(db)
    if payload.mode == "pull":
        win_payload: Dict[str, Any] = {"action": "pull", "force": True}
    else:
        win_payload = {
            "mode": "replace",
            "version": full["version"],
            "defaults": full["defaults"],
            "chats": full["chats"],
        }

    ok, res = await push_wxbot_chat_configs(win_payload, client)
    if not ok:
        raise HTTPException(
            status_code=503,
            detail=res.get("detail", "WxBot offline"),
        )
    return {
        "ok": True,
        "mode": payload.mode,
        "version": full["version"],
        "wxbot_response": res,
    }


def _raise_wxbot_proxy_error(res: Dict[str, Any]) -> None:
    code = int(res.get("status_code") or (503 if not res.get("online") else 502))
    if code not in (400, 404, 422, 502, 503):
        code = 502 if res.get("online") else 503
    raise HTTPException(status_code=code, detail=str(res.get("detail") or "WxBot error"))


@router.get("/api/wxbot/memories", dependencies=[Depends(require_bot_or_admin)])
async def list_or_get_wxbot_memories(
    room_id: Optional[str] = Query(default=None),
    include_pending: bool = Query(default=False),
    client: httpx.AsyncClient = Depends(get_http_client),
):
    """List all chat memory summaries from Windows :8765, or fetch one room if room_id is given."""
    rid = (room_id or "").strip()
    if rid:
        ok, data = await fetch_wxbot_memories(client, room_id=rid, include_pending=include_pending)
        if not ok:
            _raise_wxbot_proxy_error(data)
        return data

    ok, data = await fetch_wxbot_memories(client)
    if not ok:
        if not data.get("online"):
            return {
                "ok": True,
                "wxbot_online": False,
                "memories": [],
                "detail": str(data.get("detail") or "WxBot offline"),
            }
        _raise_wxbot_proxy_error(data)
    return {
        "ok": True,
        "wxbot_online": True,
        "memories": data.get("memories") if isinstance(data.get("memories"), list) else [],
    }


@router.get("/api/wxbot/memories/{room_id}", dependencies=[Depends(require_bot_or_admin)])
async def get_wxbot_room_memory(
    room_id: str,
    include_pending: bool = Query(default=False),
    client: httpx.AsyncClient = Depends(get_http_client),
):
    """Fetch full memory (rules, member profiles, rolling summary, optional pending lines) for one room."""
    rid = room_id.strip()
    if not rid:
        raise HTTPException(status_code=400, detail="room_id is required")
    ok, data = await fetch_wxbot_memories(client, room_id=rid, include_pending=include_pending)
    if not ok:
        _raise_wxbot_proxy_error(data)
    return data


@router.post("/api/wxbot/memories", dependencies=[Depends(require_bot_or_admin)])
async def update_wxbot_memory_from_body(
    body: Dict[str, Any],
    client: httpx.AsyncClient = Depends(get_http_client),
):
    """Edit or clear a room's memory on Windows :8765 (room_id passed in JSON body)."""
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Request body must be a JSON object")
    rid = str(body.get("room_id") or "").strip()
    if not rid:
        raise HTTPException(status_code=400, detail="room_id is required")
    ok, data = await update_wxbot_memory(rid, body, client)
    if not ok:
        _raise_wxbot_proxy_error(data)
    return data


@router.post("/api/wxbot/memories/{room_id}", dependencies=[Depends(require_bot_or_admin)])
async def update_wxbot_room_memory(
    room_id: str,
    body: Dict[str, Any],
    client: httpx.AsyncClient = Depends(get_http_client),
):
    """Edit or clear a room's memory on Windows :8765 (room_id in URL path)."""
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Request body must be a JSON object")
    rid = room_id.strip()
    if not rid:
        raise HTTPException(status_code=400, detail="room_id is required")
    ok, data = await update_wxbot_memory(rid, body, client)
    if not ok:
        _raise_wxbot_proxy_error(data)
    return data


@router.get("/api/wxbot/style-cards", dependencies=[Depends(require_bot_or_admin)])
async def list_wxbot_style_cards(
    include_json: bool = Query(default=False),
    client: httpx.AsyncClient = Depends(get_http_client),
):
    """List preset style cards from Windows :8765/style-cards."""
    ok, data = await fetch_wxbot_style_cards(client, include_json=include_json)
    if not ok:
        if not data.get("online"):
            return {
                "ok": True,
                "wxbot_online": False,
                "cards": [],
                "detail": str(data.get("detail") or "WxBot offline"),
            }
        _raise_wxbot_proxy_error(data)
    return {
        "ok": True,
        "wxbot_online": True,
        "cards": data.get("cards") if isinstance(data.get("cards"), list) else [],
    }


@router.get("/api/wxbot/style-cards/{card_id}", dependencies=[Depends(require_bot_or_admin)])
async def get_wxbot_style_card(
    card_id: str,
    client: httpx.AsyncClient = Depends(get_http_client),
):
    """Fetch full content (style_card_text + style_card_json) of one preset style card."""
    cid = card_id.strip()
    if not cid:
        raise HTTPException(status_code=400, detail="card_id is required")
    ok, data = await fetch_wxbot_style_cards(client, card_id=cid)
    if not ok:
        _raise_wxbot_proxy_error(data)
    return data


@router.post("/api/wxbot/style-cards", dependencies=[Depends(require_bot_or_admin)])
async def mutate_wxbot_style_card_from_body(
    body: Dict[str, Any],
    client: httpx.AsyncClient = Depends(get_http_client),
):
    """Upsert or delete a preset style card on Windows :8765/style-cards."""
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Request body must be a JSON object")
    ok, data = await mutate_wxbot_style_card(body, client)
    if not ok:
        _raise_wxbot_proxy_error(data)
    return data


@router.post("/api/wxbot/style-cards/{card_id}", dependencies=[Depends(require_bot_or_admin)])
async def mutate_wxbot_style_card_by_id(
    card_id: str,
    body: Dict[str, Any],
    client: httpx.AsyncClient = Depends(get_http_client),
):
    """Upsert or delete a preset style card on Windows :8765/style-cards/<card_id>."""
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Request body must be a JSON object")
    cid = card_id.strip()
    if not cid:
        raise HTTPException(status_code=400, detail="card_id is required")
    ok, data = await mutate_wxbot_style_card(body, client, card_id=cid)
    if not ok:
        _raise_wxbot_proxy_error(data)
    return data
