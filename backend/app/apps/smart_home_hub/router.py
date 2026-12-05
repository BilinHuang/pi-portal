"""Smart Home Hub API router and page renderer."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...config import DATA_DIR
from ...database import get_db
from ...dependencies import CurrentIdentity, can_launch_service, get_current_identity
from ...models import Service

router = APIRouter(prefix="/api/smarthome", tags=["smart-home-hub"])

APP_DATA_DIR = DATA_DIR / "smart_home_hub"
STATE_FILE = APP_DATA_DIR / "state.json"

DEFAULT_STATE: Dict[str, Any] = {
    "sensors": [
        {"id": "s1", "name": "客厅温度", "room": "客厅", "value": "23.4", "unit": "°C", "updated_at": ""},
        {"id": "s2", "name": "客厅湿度", "room": "客厅", "value": "52", "unit": "%", "updated_at": ""},
        {"id": "s3", "name": "书房功耗", "room": "书房", "value": "148", "unit": "W", "updated_at": ""},
        {"id": "s4", "name": "玄关人体感应", "room": "玄关", "value": "无人", "unit": "", "updated_at": ""},
    ],
    "devices": [
        {"id": "d1", "name": "客厅主灯", "room": "客厅", "kind": "light", "is_on": True, "level": 80},
        {"id": "d2", "name": "书房台灯", "room": "书房", "kind": "light", "is_on": True, "level": 65},
        {"id": "d3", "name": "卧室空调", "room": "卧室", "kind": "climate", "is_on": False, "level": 24},
        {"id": "d4", "name": "工作站插座", "room": "书房", "kind": "plug", "is_on": True, "level": 100},
    ],
    "rules": [
        {"id": "r1", "name": "日落后自动开玄关灯", "trigger": "日落 + 玄关移动", "action": "开启客厅主灯 50%", "enabled": True},
        {"id": "r2", "name": "深夜节能模式", "trigger": "每日 01:00", "action": "关闭公共区域照明", "enabled": True},
        {"id": "r3", "name": "高温自动制冷", "trigger": "客厅温度 > 27°C", "action": "开启卧室空调 24°C", "enabled": False},
    ],
}


def _require_access(identity: CurrentIdentity, db: Session) -> None:
    svc = db.query(Service).filter(Service.slug == "smart-home-hub").first()
    if svc and not can_launch_service(identity, svc):
        raise HTTPException(status_code=404, detail="Not Found")


def _load_state() -> Dict[str, Any]:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    now = datetime.now(timezone.utc).isoformat()
    initial = json.loads(json.dumps(DEFAULT_STATE))
    for s in initial["sensors"]:
        s["updated_at"] = now
    STATE_FILE.write_text(json.dumps(initial, ensure_ascii=False, indent=2), encoding="utf-8")
    return initial


def _save_state(state: Dict[str, Any]) -> Dict[str, Any]:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return state


class DeviceCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    room: str = Field(default="客厅", max_length=32)
    kind: str = Field(default="switch", max_length=24)


class DevicePatch(BaseModel):
    is_on: Optional[bool] = None
    level: Optional[int] = None


class RuleCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    trigger: str = Field(..., min_length=1, max_length=120)
    action: str = Field(..., min_length=1, max_length=120)


class RulePatch(BaseModel):
    enabled: bool


@router.get("/state")
def get_state(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    return _load_state()


@router.post("/devices")
def add_device(
    body: DeviceCreate,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    item = {
        "id": uuid.uuid4().hex[:8],
        "name": body.name.strip(),
        "room": body.room.strip() or "默认",
        "kind": body.kind.strip() or "switch",
        "is_on": False,
        "level": 100,
    }
    state["devices"].append(item)
    _save_state(state)
    return item


@router.patch("/devices/{device_id}")
def update_device(
    device_id: str,
    body: DevicePatch,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    for d in state["devices"]:
        if d["id"] == device_id:
            if body.is_on is not None:
                d["is_on"] = body.is_on
            if body.level is not None:
                d["level"] = max(0, min(100, body.level))
            _save_state(state)
            return d
    raise HTTPException(status_code=404, detail="Device not found")


@router.delete("/devices/{device_id}")
def delete_device(
    device_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    state["devices"] = [d for d in state["devices"] if d["id"] != device_id]
    _save_state(state)
    return {"ok": True}


@router.post("/rules")
def add_rule(
    body: RuleCreate,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    rule = {
        "id": uuid.uuid4().hex[:8],
        "name": body.name.strip(),
        "trigger": body.trigger.strip(),
        "action": body.action.strip(),
        "enabled": True,
    }
    state["rules"].append(rule)
    _save_state(state)
    return rule


@router.patch("/rules/{rule_id}")
def toggle_rule(
    rule_id: str,
    body: RulePatch,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    for r in state["rules"]:
        if r["id"] == rule_id:
            r["enabled"] = body.enabled
            _save_state(state)
            return r
    raise HTTPException(status_code=404, detail="Rule not found")


@router.delete("/rules/{rule_id}")
def delete_rule(
    rule_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    state["rules"] = [r for r in state["rules"] if r["id"] != rule_id]
    _save_state(state)
    return {"ok": True}


def render_page(service: Service, identity: CurrentIdentity) -> str:
    html = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    return html.replace("__SERVICE_NAME__", service.name)
