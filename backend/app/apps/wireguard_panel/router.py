"""Network Tunnel (15+) — Cloudflare Tunnel ingress, Access gates & WireGuard peers."""
from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...config import DATA_DIR
from ...database import get_db
from ...dependencies import CurrentIdentity, can_launch_service, get_current_identity
from ...models import Service

router = APIRouter(prefix="/api/tunnel", tags=["wireguard-panel"])

APP_DATA_DIR = DATA_DIR / "wireguard_panel"
STATE_FILE = APP_DATA_DIR / "state.json"

DEFAULT_STATE: Dict[str, Any] = {
    "routes": [
        {"id": "rt1", "hostname": "portal.example.com", "service": "http://localhost:8000", "cf_access": False, "enabled": True},
        {"id": "rt2", "hostname": "vault.example.com", "service": "http://localhost:18222", "cf_access": True, "enabled": True},
        {"id": "rt3", "hostname": "git.example.com", "service": "http://localhost:13000", "cf_access": True, "enabled": True},
    ],
    "peers": [
        {"id": "wg1", "name": "iPhone 16 Pro", "allowed_ips": "10.8.0.2/32", "endpoint": "auto", "enabled": True},
        {"id": "wg2", "name": "MacBook Pro", "allowed_ips": "10.8.0.3/32", "endpoint": "auto", "enabled": True},
    ],
}


def _require_access(identity: CurrentIdentity, db: Session) -> None:
    svc = db.query(Service).filter(Service.slug == "wireguard-panel").first()
    if svc and not can_launch_service(identity, svc):
        raise HTTPException(status_code=404, detail="Not Found")


def _require_admin(identity: CurrentIdentity) -> None:
    if not identity.is_admin:
        raise HTTPException(status_code=404, detail="Not Found")


def _load_state() -> Dict[str, Any]:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    initial = json.loads(json.dumps(DEFAULT_STATE))
    STATE_FILE.write_text(json.dumps(initial, ensure_ascii=False, indent=2), encoding="utf-8")
    return initial


def _save_state(state: Dict[str, Any]) -> None:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


class RouteCreate(BaseModel):
    hostname: str = Field(..., min_length=3, max_length=128)
    service: str = Field(..., min_length=4, max_length=128)
    cf_access: bool = True


class TogglePatch(BaseModel):
    enabled: bool


class PeerCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    allowed_ips: str = Field(..., min_length=4, max_length=64)


@router.get("/state")
def get_tunnel_state(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    return {
        "is_admin": identity.is_admin,
        "binaries": {
            "cloudflared": bool(shutil.which("cloudflared")),
            "wg": bool(shutil.which("wg")),
        },
        "routes": state["routes"],
        "peers": state["peers"],
    }


@router.post("/routes")
def add_route(
    body: RouteCreate,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    _require_admin(identity)
    state = _load_state()
    item = {
        "id": uuid.uuid4().hex[:8],
        "hostname": body.hostname.strip(),
        "service": body.service.strip(),
        "cf_access": body.cf_access,
        "enabled": True,
    }
    state["routes"].append(item)
    _save_state(state)
    return item


@router.patch("/routes/{route_id}")
def toggle_route(
    route_id: str,
    body: TogglePatch,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    _require_admin(identity)
    state = _load_state()
    for r in state["routes"]:
        if r["id"] == route_id:
            r["enabled"] = body.enabled
            _save_state(state)
            return r
    raise HTTPException(status_code=404, detail="Route not found")


@router.delete("/routes/{route_id}")
def delete_route(
    route_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    _require_admin(identity)
    state = _load_state()
    state["routes"] = [r for r in state["routes"] if r["id"] != route_id]
    _save_state(state)
    return {"ok": True}


@router.post("/peers")
def add_peer(
    body: PeerCreate,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    _require_admin(identity)
    state = _load_state()
    item = {
        "id": uuid.uuid4().hex[:8],
        "name": body.name.strip(),
        "allowed_ips": body.allowed_ips.strip(),
        "endpoint": "auto",
        "enabled": True,
    }
    state["peers"].append(item)
    _save_state(state)
    return item


@router.patch("/peers/{peer_id}")
def toggle_peer(
    peer_id: str,
    body: TogglePatch,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    _require_admin(identity)
    state = _load_state()
    for p in state["peers"]:
        if p["id"] == peer_id:
            p["enabled"] = body.enabled
            _save_state(state)
            return p
    raise HTTPException(status_code=404, detail="Peer not found")


@router.delete("/peers/{peer_id}")
def delete_peer(
    peer_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    _require_admin(identity)
    state = _load_state()
    state["peers"] = [p for p in state["peers"] if p["id"] != peer_id]
    _save_state(state)
    return {"ok": True}


def render_page(service: Service, identity: CurrentIdentity) -> str:
    html = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    return html.replace("__SERVICE_NAME__", service.name)
