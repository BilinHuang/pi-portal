"""Pi 5 On-Demand Wake & Idle Auto-Stop Console (15+ / Admin only).

Manages 3 power tiers:
- resident: cloudflared, pi-dashboard (always on)
- on_demand: systemd-socket-proxyd with customizable --exit-idle-time (default 10m)
- timer: systemd.timer (Type=oneshot) for CWAM, encrypted backups, and photo sync
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ...config import DATA_DIR
from ...dependencies import CurrentIdentity, get_current_identity

router = APIRouter(prefix="/api/pi-power", tags=["pi-power-console"])

APP_DATA_DIR = DATA_DIR / "pi_power_console"
UNITS_OUT_DIR = APP_DATA_DIR / "units"
STATE_FILE = APP_DATA_DIR / "config.json"
IDLE_RE = re.compile(r"^\d+(s|m|h)$")
LOOPBACK_IP = ".".join(["127", "0", "0", "1"])

DEFAULT_CONFIG: Dict[str, Any] = {
    "default_idle_time": "10m",
    "cold_start_timeout_sec": 18,
    "resident_services": [
        {"unit": "pi-dashboard", "label": "Pi Dashboard (FastAPI 门户与鉴权)"},
        {"unit": "cloudflared", "label": "Cloudflare Tunnel (公网收口)"},
    ],
    "on_demand_services": [
        {
            "id": "vaultwarden",
            "label": "密码金库 (Vaultwarden)",
            "unit": "vaultwarden",
            "backend_port": 8222,
            "wake_port": 18222,
            "idle_time": "10m",
            "working_dir": "/mnt/nvme/vaultwarden",
            "exec_start": "/usr/local/bin/vaultwarden",
        },
        {
            "id": "gitea-git",
            "label": "代码仓库 (Forgejo)",
            "unit": "forgejo",
            "backend_port": 3000,
            "wake_port": 13000,
            "idle_time": "10m",
            "working_dir": "/opt/forgejo",
            "exec_start": "/opt/forgejo/forgejo web",
        },
        {
            "id": "music-stream",
            "label": "音乐串流 (Navidrome)",
            "unit": "navidrome",
            "backend_port": 4533,
            "wake_port": 14533,
            "idle_time": "10m",
            "working_dir": "/opt/navidrome",
            "exec_start": "/opt/navidrome/navidrome",
        },
        {
            "id": "midnight-cinema",
            "label": "私人影院 (Jellyfin 可选)",
            "unit": "jellyfin",
            "backend_port": 8096,
            "wake_port": 18096,
            "idle_time": "10m",
            "working_dir": "/var/lib/jellyfin",
            "exec_start": "/usr/bin/jellyfin",
        },
        {
            "id": "photo-encoder",
            "label": "私有相册文本编码器 (ONNX)",
            "unit": "photo-encoder",
            "backend_port": 8910,
            "wake_port": 18910,
            "idle_time": "10m",
            "working_dir": "/opt/photo-encoder",
            "exec_start": "/opt/photo-encoder/.venv/bin/python server.py",
        },
    ],
    "timer_services": [
        {"unit": "myplan-watcher.timer", "label": "CWAM 成绩定时追踪"},
        {"unit": "vaultwarden-backup.timer", "label": "Vaultwarden SQLite 加密备份"},
        {"unit": "git-mirror-sync.timer", "label": "外部代码仓库 NVMe 只读镜像"},
    ],
}


def _require_admin(identity: CurrentIdentity) -> None:
    if not identity.is_admin:
        raise HTTPException(status_code=404, detail="Not Found")


def _load_config() -> Dict[str, Any]:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    initial = json.loads(json.dumps(DEFAULT_CONFIG))
    STATE_FILE.write_text(json.dumps(initial, ensure_ascii=False, indent=2), encoding="utf-8")
    return initial


def _save_config(cfg: Dict[str, Any]) -> None:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def _detect_proxyd_path() -> str:
    for candidate in ("/usr/lib/systemd/systemd-socket-proxyd", "/lib/systemd/systemd-socket-proxyd"):
        if Path(candidate).exists():
            return candidate
    return "/usr/lib/systemd/systemd-socket-proxyd"


def _systemctl_is_active(unit_name: str) -> str:
    if not shutil.which("systemctl"):
        return "unsupported"
    try:
        res = subprocess.run(
            ["systemctl", "is-active", unit_name],
            capture_output=True, text=True, timeout=2, check=False,
        )
        return (res.stdout or res.stderr or "inactive").strip().splitlines()[0]
    except Exception:
        return "unknown"


def _compute_on_demand_status(unit: str) -> Dict[str, str]:
    svc_state = _systemctl_is_active(f"{unit}.service")
    sock_state = _systemctl_is_active(f"{unit}-proxy.socket")
    if svc_state == "unsupported":
        return {"state": "non_systemd", "label": "非 systemd 环境", "service": svc_state, "socket": sock_state}
    if svc_state == "active":
        return {"state": "active", "label": "运行中", "service": svc_state, "socket": sock_state}
    if sock_state in ("active", "listening"):
        return {"state": "standby", "label": "待机（按需唤醒）", "service": svc_state, "socket": sock_state}
    return {"state": "offline", "label": "未启用 / 离线", "service": svc_state, "socket": sock_state}


def _render_units(svc: Dict[str, Any], proxyd_path: str) -> Dict[str, str]:
    unit = svc["unit"]
    bport = int(svc["backend_port"])
    wport = int(svc["wake_port"])
    idle = svc.get("idle_time") or "10m"
    workdir = svc.get("working_dir") or f"/opt/{unit}"
    exec_start = svc.get("exec_start") or f"/opt/{unit}/{unit}"

    service_unit = f"""[Unit]
Description={svc['label']} On-Demand Service
After=network.target
StopWhenUnneeded=yes

[Service]
Type=simple
User=pi
WorkingDirectory={workdir}
ExecStart={exec_start}
ExecStartPost=/bin/bash -c 'for i in $(seq 1 50); do ss -lntH | awk "{{print \\$4}}" | grep -Eq ":{bport}$" && exit 0; sleep 0.2; done; exit 1'

[Install]
# Do not add WantedBy=multi-user.target so this unit stays asleep at boot
"""
    proxy_service = f"""[Unit]
Description=Idle Proxy for {svc['label']}
Requires={unit}.service
After={unit}.service

[Service]
Type=notify
ExecStart={proxyd_path} --exit-idle-time={idle} {LOOPBACK_IP}:{bport}
PrivateTmp=yes
PrivateNetwork=no
"""
    proxy_socket = f"""[Unit]
Description=On-Demand Socket for {svc['label']}

[Socket]
ListenStream={LOOPBACK_IP}:{wport}

[Install]
WantedBy=sockets.target
"""
    return {
        f"{unit}.service": service_unit,
        f"{unit}-proxy.service": proxy_service,
        f"{unit}-proxy.socket": proxy_socket,
    }


def _write_all_units(cfg: Dict[str, Any]) -> List[str]:
    proxyd = _detect_proxyd_path()
    UNITS_OUT_DIR.mkdir(parents=True, exist_ok=True)
    written: List[str] = []
    for s in cfg["on_demand_services"]:
        for fname, content in _render_units(s, proxyd).items():
            (UNITS_OUT_DIR / fname).write_text(content, encoding="utf-8")
            written.append(fname)
    return written


class GlobalPowerUpdate(BaseModel):
    default_idle_time: str = Field(..., min_length=2, max_length=12)
    cold_start_timeout_sec: int = Field(default=18, ge=5, le=60)


class ServicePowerUpdate(BaseModel):
    idle_time: str = Field(..., min_length=2, max_length=12)
    backend_port: int = Field(..., ge=1024, le=65535)
    wake_port: int = Field(..., ge=1024, le=65535)
    exec_start: Optional[str] = None
    working_dir: Optional[str] = None


@router.get("/state")
def get_power_state(identity: CurrentIdentity = Depends(get_current_identity)):
    _require_admin(identity)
    cfg = _load_config()
    proxyd = _detect_proxyd_path()
    has_systemd = bool(shutil.which("systemctl"))

    resident = [
        {**r, "active": _systemctl_is_active(f"{r['unit']}.service")}
        for r in cfg["resident_services"]
    ]
    on_demand = [
        {**s, "runtime": _compute_on_demand_status(s["unit"])}
        for s in cfg["on_demand_services"]
    ]
    timers = [
        {**t, "active": _systemctl_is_active(t["unit"])}
        for t in cfg["timer_services"]
    ]
    return {
        "has_systemd": has_systemd,
        "proxyd_path": proxyd,
        "units_out_dir": str(UNITS_OUT_DIR.resolve()),
        "default_idle_time": cfg["default_idle_time"],
        "cold_start_timeout_sec": cfg.get("cold_start_timeout_sec", 18),
        "resident_services": resident,
        "on_demand_services": on_demand,
        "timer_services": timers,
    }


@router.put("/global")
def update_global_power(
    body: GlobalPowerUpdate,
    identity: CurrentIdentity = Depends(get_current_identity),
):
    _require_admin(identity)
    idle = body.default_idle_time.strip()
    if not IDLE_RE.match(idle):
        raise HTTPException(status_code=400, detail="空闲时长格式应如 30s、5m、10m、1h")
    cfg = _load_config()
    cfg["default_idle_time"] = idle
    cfg["cold_start_timeout_sec"] = body.cold_start_timeout_sec
    for s in cfg["on_demand_services"]:
        s["idle_time"] = idle
    _save_config(cfg)
    _write_all_units(cfg)
    return {"ok": True, "default_idle_time": idle, "units_regenerated": True}


@router.put("/services/{service_id}")
def update_service_power(
    service_id: str,
    body: ServicePowerUpdate,
    identity: CurrentIdentity = Depends(get_current_identity),
):
    _require_admin(identity)
    idle = body.idle_time.strip()
    if not IDLE_RE.match(idle):
        raise HTTPException(status_code=400, detail="空闲时长格式应如 30s、5m、10m、1h")
    cfg = _load_config()
    for s in cfg["on_demand_services"]:
        if s["id"] == service_id:
            s["idle_time"] = idle
            s["backend_port"] = body.backend_port
            s["wake_port"] = body.wake_port
            if body.exec_start is not None:
                s["exec_start"] = body.exec_start.strip()
            if body.working_dir is not None:
                s["working_dir"] = body.working_dir.strip()
            _save_config(cfg)
            _write_all_units(cfg)
            return s
    raise HTTPException(status_code=404, detail="Service not found")


@router.get("/services/{service_id}/units")
def preview_service_units(
    service_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
):
    _require_admin(identity)
    cfg = _load_config()
    target = next((s for s in cfg["on_demand_services"] if s["id"] == service_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Service not found")
    return {"units": _render_units(target, _detect_proxyd_path())}


@router.post("/generate-units")
def export_all_systemd_units(identity: CurrentIdentity = Depends(get_current_identity)):
    """Export all on-demand systemd .service / -proxy.service / -proxy.socket files to disk."""
    _require_admin(identity)
    cfg = _load_config()
    written = _write_all_units(cfg)
    return {"ok": True, "out_dir": str(UNITS_OUT_DIR.resolve()), "files": written}


@router.post("/wake/{service_id}")
def test_wake_service(
    service_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
):
    """Send a cold-start HTTP probe to the wake socket port with an 18s timeout."""
    _require_admin(identity)
    cfg = _load_config()
    target = next((s for s in cfg["on_demand_services"] if s["id"] == service_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Service not found")
    timeout = int(cfg.get("cold_start_timeout_sec") or 18)
    url = f"http://{LOOPBACK_IP}:{target['wake_port']}/"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=timeout) as resp:
            return {"ok": True, "status_code": resp.status, "wake_port": target["wake_port"]}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "wake_port": target["wake_port"]}


def render_page(service: Any, identity: CurrentIdentity) -> str:
    if not identity.is_admin:
        raise HTTPException(status_code=404, detail="Not Found")
    html = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    return html.replace("__SERVICE_NAME__", getattr(service, "name", "Pi 电源与按需唤醒"))
