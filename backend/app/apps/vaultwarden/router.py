"""Vaultwarden (15+) — wrapper console, health probe, hardening checklist & backup trigger."""
from __future__ import annotations

import ipaddress
import json
import os
import subprocess
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...config import DATA_DIR
from ...database import get_db
from ...dependencies import CurrentIdentity, ensure_service_access, get_current_identity
from ...models import Service

router = APIRouter(prefix="/api/vault", tags=["vaultwarden"])

APP_DATA_DIR = DATA_DIR / "vaultwarden"
STATE_FILE = APP_DATA_DIR / "state.json"
_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")

DEFAULT_STATE: Dict[str, Any] = {
    "config": {
        "local_url": os.getenv("VAULTWARDEN_URL", "http://localhost:8222"),
        "public_url": os.getenv("VAULTWARDEN_PUBLIC_URL", ""),
    },
    "hardening": {
        "signups_disabled": True,
        "twofa_enabled": True,
        "cf_access_enabled": False,
        "offsite_backup_cron": False,
    },
    "backups": [],
}


def _require_access(identity: CurrentIdentity, db: Session) -> None:
    ensure_service_access("vaultwarden", identity, db)


def _validate_local_http_url(raw_url: str) -> str:
    cleaned = raw_url.strip().rstrip("/")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(status_code=400, detail="仅支持 http 或 https 服务地址")
    if parsed.username or parsed.password:
        raise HTTPException(status_code=400, detail="服务地址不允许包含凭据")
    host = parsed.hostname.lower()
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        return cleaned
    try:
        ip = ipaddress.ip_address(host)
        if not (ip.is_unspecified or ip.is_link_local or ip.is_multicast):
            if ip.is_loopback or ip.is_private or (ip.version == 4 and ip in _TAILSCALE_NET):
                return cleaned
    except ValueError:
        pass
    raise HTTPException(
        status_code=400,
        detail="Vaultwarden 本地地址仅允许本机、局域网私有 IP、Tailscale 或 .local 主机",
    )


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


def _probe_vaultwarden(url: str) -> Dict[str, Any]:
    try:
        safe_url = _validate_local_http_url(url)
        with urllib.request.urlopen(urllib.request.Request(f"{safe_url}/alive", method="GET"), timeout=2) as resp:
            return {"online": 200 <= resp.status < 300, "status_code": resp.status, "error": None}
    except Exception as exc:
        return {"online": False, "status_code": None, "error": str(exc)}


class VaultConfigUpdate(BaseModel):
    local_url: str = Field(..., min_length=4)
    public_url: str = Field(default="")


class HardeningUpdate(BaseModel):
    signups_disabled: bool
    twofa_enabled: bool
    cf_access_enabled: bool
    offsite_backup_cron: bool


@router.get("/state")
def get_vault_state(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    return {
        "is_admin": identity.is_admin,
        "config": state["config"],
        "health": _probe_vaultwarden(state["config"]["local_url"]),
        "hardening": state["hardening"],
        "backups": state["backups"][:15],
    }


@router.put("/config")
def update_vault_config(
    body: VaultConfigUpdate,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    if not identity.is_admin:
        raise HTTPException(status_code=404, detail="Not Found")
    state = _load_state()
    state["config"]["local_url"] = _validate_local_http_url(body.local_url)
    state["config"]["public_url"] = body.public_url.strip().rstrip("/")
    _save_state(state)
    return {"config": state["config"], "health": _probe_vaultwarden(state["config"]["local_url"])}


@router.put("/hardening")
def update_hardening(
    body: HardeningUpdate,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    if not identity.is_admin:
        raise HTTPException(status_code=404, detail="Not Found")
    state = _load_state()
    state["hardening"] = body.model_dump()
    _save_state(state)
    return state["hardening"]


@router.post("/backup")
def run_encrypted_backup(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    if not identity.is_admin:
        raise HTTPException(status_code=404, detail="Not Found")
    script = Path(__file__).with_name("backup_vaultwarden.sh")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    proc = subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=60, check=False)
    record = {
        "at": now,
        "ok": proc.returncode == 0,
        "message": (proc.stdout or proc.stderr or "").strip()[:200] or ("备份成功" if proc.returncode == 0 else "备份失败"),
    }
    state = _load_state()
    state["backups"].insert(0, record)
    state["backups"] = state["backups"][:25]
    _save_state(state)
    return record


def render_page(service: Service, identity: CurrentIdentity) -> str:
    html = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    return html.replace("__SERVICE_NAME__", service.name)
