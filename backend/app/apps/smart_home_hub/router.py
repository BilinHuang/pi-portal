"""Smart Home Hub (6+) — ESP32 telemetry & LAN status panel with admin-only WOL."""
from __future__ import annotations

import json
import os
import re
import socket
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...config import DATA_DIR
from ...database import get_db
from ...dependencies import CurrentIdentity, can_launch_service, get_current_identity
from ...models import Service

router = APIRouter(prefix="/api/smarthome", tags=["smart-home-hub"])

APP_DATA_DIR = DATA_DIR / "smart_home_hub"
STATE_FILE = APP_DATA_DIR / "state.json"
ESP32_TOKEN = os.getenv("SMARTHOME_ESP32_TOKEN", "").strip()
MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})$")

DEFAULT_STATE: Dict[str, Any] = {
    "esp32_nodes": [
        {
            "id": "esp32-living",
            "name": "客厅环境节点",
            "room": "客厅",
            "online": True,
            "battery": 92,
            "rssi": -54,
            "readings": {"温度": "23.4 °C", "湿度": "52 %"},
            "last_seen": "",
        },
        {
            "id": "esp32-study",
            "name": "书房桌面节点",
            "room": "书房",
            "online": True,
            "battery": 100,
            "rssi": -46,
            "readings": {"温度": "24.1 °C", "光照": "310 lx"},
            "last_seen": "",
        },
    ],
    "lan_devices": [
        {
            "id": "lan-mac",
            "name": "MacBook Pro",
            "host": "macbook.local",
            "port": 11434,
            "mac": "AA:BB:CC:DD:EE:01",
            "online": False,
            "last_checked": "",
        },
        {
            "id": "lan-tx5",
            "name": "天选 5 Pro",
            "host": "tianxuan.local",
            "port": 22,
            "mac": "AA:BB:CC:DD:EE:02",
            "online": False,
            "last_checked": "",
        },
    ],
}


def _require_access(identity: CurrentIdentity, db: Session) -> None:
    svc = db.query(Service).filter(Service.slug == "smart-home-hub").first()
    if svc and not can_launch_service(identity, svc):
        raise HTTPException(status_code=404, detail="Not Found")


def _require_admin(identity: CurrentIdentity) -> None:
    if not identity.is_admin:
        raise HTTPException(status_code=404, detail="Not Found")


def _load_state() -> Dict[str, Any]:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    if STATE_FILE.exists():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if "esp32_nodes" in data and "lan_devices" in data:
                return data
        except Exception:
            pass
    now = datetime.now(timezone.utc).isoformat()
    initial = json.loads(json.dumps(DEFAULT_STATE))
    for n in initial["esp32_nodes"]:
        n["last_seen"] = now
    STATE_FILE.write_text(json.dumps(initial, ensure_ascii=False, indent=2), encoding="utf-8")
    return initial


def _save_state(state: Dict[str, Any]) -> Dict[str, Any]:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return state


def _tcp_probe(host: str, port: int, timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _send_wol_magic_packet(mac: str) -> None:
    clean = mac.replace(":", "").replace("-", "").strip()
    if len(clean) != 12:
        raise ValueError("MAC 地址格式无效")
    payload = bytes.fromhex("FF" * 6 + clean * 16)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.sendto(payload, ("255.255.255.255", 9))


class Esp32ReportPayload(BaseModel):
    node_id: str = Field(..., min_length=1, max_length=64)
    name: Optional[str] = None
    room: Optional[str] = None
    battery: Optional[int] = Field(default=None, ge=0, le=100)
    rssi: Optional[int] = None
    readings: Dict[str, Any] = Field(default_factory=dict)


class LanDeviceCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    host: str = Field(..., min_length=1, max_length=128)
    port: int = Field(default=22, ge=1, le=65535)
    mac: str = Field(default="", max_length=32)


@router.get("/state")
def get_state(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    now = datetime.now(timezone.utc)
    nodes = []
    for n in state["esp32_nodes"]:
        item = dict(n)
        if item.get("last_seen"):
            try:
                dt = datetime.fromisoformat(item["last_seen"])
                item["online"] = (now - dt).total_seconds() < 600
            except Exception:
                pass
        nodes.append(item)
    return {
        "is_admin": identity.is_admin,
        "esp32_nodes": nodes,
        "lan_devices": state["lan_devices"],
    }


@router.post("/esp32/report")
def ingest_esp32_report(
    body: Esp32ReportPayload,
    x_esp32_token: Optional[str] = Header(default=None),
    identity: CurrentIdentity = Depends(get_current_identity),
):
    """Receive lightweight HTTP telemetry pushes from ESP32 nodes."""
    token_ok = bool(ESP32_TOKEN) and x_esp32_token == ESP32_TOKEN
    if not token_ok and not identity.is_admin:
        raise HTTPException(status_code=404, detail="Not Found")

    state = _load_state()
    now = datetime.now(timezone.utc).isoformat()
    existing = next((n for n in state["esp32_nodes"] if n["id"] == body.node_id), None)
    if existing:
        if body.name:
            existing["name"] = body.name.strip()
        if body.room:
            existing["room"] = body.room.strip()
        if body.battery is not None:
            existing["battery"] = body.battery
        if body.rssi is not None:
            existing["rssi"] = body.rssi
        if body.readings:
            existing["readings"] = {str(k): str(v) for k, v in body.readings.items()}
        existing["online"] = True
        existing["last_seen"] = now
        node = existing
    else:
        node = {
            "id": body.node_id.strip(),
            "name": (body.name or body.node_id).strip(),
            "room": (body.room or "未分组").strip(),
            "online": True,
            "battery": body.battery,
            "rssi": body.rssi,
            "readings": {str(k): str(v) for k, v in body.readings.items()},
            "last_seen": now,
        }
        state["esp32_nodes"].append(node)
    _save_state(state)
    return {"ok": True, "node": node}


@router.post("/lan/probe")
def probe_lan_devices(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    now = datetime.now(timezone.utc).isoformat()
    for d in state["lan_devices"]:
        d["online"] = _tcp_probe(d["host"], int(d.get("port") or 22))
        d["last_checked"] = now
    _save_state(state)
    return {"lan_devices": state["lan_devices"]}


@router.post("/lan")
def add_lan_device(
    body: LanDeviceCreate,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    _require_admin(identity)
    mac = body.mac.strip().upper()
    if mac and not MAC_RE.match(mac):
        raise HTTPException(status_code=400, detail="MAC 地址格式应为 AA:BB:CC:DD:EE:FF")
    state = _load_state()
    item = {
        "id": uuid.uuid4().hex[:8],
        "name": body.name.strip(),
        "host": body.host.strip(),
        "port": body.port,
        "mac": mac,
        "online": False,
        "last_checked": "",
    }
    state["lan_devices"].append(item)
    _save_state(state)
    return item


@router.delete("/lan/{device_id}")
def delete_lan_device(
    device_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    _require_admin(identity)
    state = _load_state()
    state["lan_devices"] = [d for d in state["lan_devices"] if d["id"] != device_id]
    _save_state(state)
    return {"ok": True}


@router.post("/lan/{device_id}/wol")
def wake_lan_device(
    device_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Send a Wake-on-LAN magic packet (admin only)."""
    _require_access(identity, db)
    _require_admin(identity)
    state = _load_state()
    target = next((d for d in state["lan_devices"] if d["id"] == device_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Device not found")
    mac = (target.get("mac") or "").strip()
    if not mac or not MAC_RE.match(mac):
        raise HTTPException(status_code=400, detail="该设备未配置有效 MAC 地址")
    try:
        _send_wol_magic_packet(mac)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"WOL 发送失败: {exc}")
    return {"ok": True, "device": target["name"], "mac": mac}


def render_page(service: Service, identity: CurrentIdentity) -> str:
    html = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    return html.replace("__SERVICE_NAME__", service.name)
