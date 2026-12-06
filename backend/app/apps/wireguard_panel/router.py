"""Network Tunnel (15+) — Cloudflare Tunnel Overview & Sydney Dual-Channel Proxy (sing-box).

Tab 1: Cloudflare 入口总览
  - Real systemd health check for cloudflared (status, uptime, memory, PID)
  - Live local port & on-demand socket probe for each route
  - SQLite route ledger (tunnel_routes) with Access flag & optional Cloudflare Tunnel API sync/push

Tab 2: 悉尼回程代理 (sing-box)
  - Primary channel: VLESS + WebSocket behind CF Tunnel (loopback listen, zero exposed ports, CF preferred IP)
  - Backup channel: VLESS + Reality (sing-box-direct.service, stopped by default, on-demand start + auto-sleep + idle stop + on-demand CF DDNS)
  - Private high-entropy subscription URL for Clash (Mihomo/OpenClash) & Shadowrocket with AU/AI split rules
  - One-click credential rotation (UUID, WS path, Reality x25519 keypair, ShortID) & live usage/masked IP status
"""
from __future__ import annotations

import base64
import ipaddress
import json
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...config import DATA_DIR
from ...database import SessionLocal, get_db
from ...dependencies import CurrentIdentity, ensure_service_access, get_current_identity
from ...models import Service, TunnelRoute, TunnelSetting

router = APIRouter(prefix="/api/tunnel", tags=["wireguard-panel"])

APP_DATA_DIR = DATA_DIR / "wireguard_panel"
SINGBOX_DIR = APP_DATA_DIR / "sing-box"
LOOPBACK_IP = ".".join(["127", "0", "0", "1"])
CF_API_BASE = "https://api.cloudflare.com/client/v4"
UNIT_NAME_RE = re.compile(r"^[a-zA-Z0-9._@-]{0,64}$")
HOSTNAME_RE = re.compile(r"^[a-zA-Z0-9.-]{3,160}$")

# Background watchdog for on-demand direct channel auto-stop & idle timeout
_direct_watchdog_lock = threading.Lock()
_direct_watchdog_stop: Optional[threading.Event] = None
_exit_ip_cache: Dict[str, Any] = {"ip": "", "fetched_at": 0.0}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _require_access(identity: CurrentIdentity, db: Session) -> None:
    ensure_service_access("wireguard-panel", identity, db)


def _require_admin(identity: CurrentIdentity) -> None:
    if not identity.is_admin:
        raise HTTPException(status_code=404, detail="Not Found")


# ---------------------------------------------------------------------------
# Keypair & credential helpers
# ---------------------------------------------------------------------------
def _generate_reality_keypair() -> Tuple[str, str]:
    """Generate X25519 keypair (base64url raw without padding) for VLESS Reality."""
    if shutil.which("sing-box"):
        try:
            res = subprocess.run(
                ["sing-box", "generate", "reality-keypair"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            priv, pub = "", ""
            for line in (res.stdout or "").splitlines():
                if line.startswith("PrivateKey:"):
                    priv = line.split(":", 1)[1].strip()
                elif line.startswith("PublicKey:"):
                    pub = line.split(":", 1)[1].strip()
            if priv and pub:
                return priv, pub
        except Exception:
            pass
    try:
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        from cryptography.hazmat.primitives.serialization import (
            Encoding,
            NoEncryption,
            PrivateFormat,
            PublicFormat,
        )

        key = X25519PrivateKey.generate()
        priv_raw = key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
        pub_raw = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        priv = base64.urlsafe_b64encode(priv_raw).decode("ascii").rstrip("=")
        pub = base64.urlsafe_b64encode(pub_raw).decode("ascii").rstrip("=")
        return priv, pub
    except Exception:
        return (
            base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii").rstrip("="),
            base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii").rstrip("="),
        )


def _default_cf_api() -> Dict[str, Any]:
    return {
        "account_id": "",
        "tunnel_id": "",
        "zone_id": "",
        "api_token": "",
        "dashboard_url": "https://one.dash.cloudflare.com/",
    }


def _default_proxy_config() -> Dict[str, Any]:
    priv, pub = _generate_reality_keypair()
    return {
        "cf_enabled": True,
        "cf_subdomain": "syd-cf.yellowbilly.world",
        "cf_preferred_ip": "",
        "cf_listen_port": 18443,
        "ws_path": f"/ws-{secrets.token_hex(6)}",
        "uuid": str(uuid.uuid4()),
        "direct_enabled": False,
        "direct_subdomain": "syd-direct.yellowbilly.world",
        "direct_listen_port": 28443,
        "direct_public_port": 28443,
        "reality_sni": "www.apple.com",
        "reality_private_key": priv,
        "reality_public_key": pub,
        "reality_short_id": secrets.token_hex(4),
        "direct_auto_stop_hours": 4,
        "direct_idle_minutes": 30,
        "direct_started_at": None,
        "direct_expires_at": None,
        "direct_ddns_enabled": False,
        "direct_ddns_cleanup_on_stop": True,
        "direct_ddns_record_id": "",
        "sub_token": secrets.token_urlsafe(32),
        "policy_mode": "select",  # select | fallback | url-test
        "clash_api_port": 19090,
        "traffic": {
            "today_date": _utc_now().strftime("%Y-%m-%d"),
            "today_rx": 0,
            "today_tx": 0,
            "month_key": _utc_now().strftime("%Y-%m"),
            "month_rx": 0,
            "month_tx": 0,
            "last_raw_rx": 0,
            "last_raw_tx": 0,
        },
    }


def _get_setting(db: Session, key: str, default_factory) -> Dict[str, Any]:
    row = db.query(TunnelSetting).filter(TunnelSetting.key == key).first()
    if row:
        try:
            parsed = json.loads(row.value)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    initial = default_factory()
    if row:
        row.value = json.dumps(initial, ensure_ascii=False)
    else:
        db.add(TunnelSetting(key=key, value=json.dumps(initial, ensure_ascii=False)))
    db.commit()
    return initial


def _save_setting(db: Session, key: str, data: Dict[str, Any]) -> None:
    raw = json.dumps(data, ensure_ascii=False)
    row = db.query(TunnelSetting).filter(TunnelSetting.key == key).first()
    if row:
        row.value = raw
        row.updated_at = _utc_now()
    else:
        db.add(TunnelSetting(key=key, value=raw))
    db.commit()


def _ensure_default_routes(db: Session) -> List[TunnelRoute]:
    rows = db.query(TunnelRoute).order_by(TunnelRoute.category.asc(), TunnelRoute.hostname.asc()).all()
    if rows:
        return rows
    defaults = [
        TunnelRoute(
            hostname="dashboard.yellowbilly.world",
            service_url=f"http://{LOOPBACK_IP}:8000",
            cf_access=True,
            wake_unit="pi-dashboard",
            category="web",
            note="Pi 5 隐形门户主入口",
            source="local",
        ),
        TunnelRoute(
            hostname="vault.yellowbilly.world",
            service_url=f"http://{LOOPBACK_IP}:18222",
            cf_access=True,
            wake_unit="vaultwarden",
            category="web",
            note="密码金库（按需唤醒）",
            source="local",
        ),
        TunnelRoute(
            hostname="git.yellowbilly.world",
            service_url=f"http://{LOOPBACK_IP}:13000",
            cf_access=True,
            wake_unit="forgejo",
            category="web",
            note="代码仓库（按需唤醒）",
            source="local",
        ),
        TunnelRoute(
            hostname="syd-cf.yellowbilly.world",
            service_url=f"http://{LOOPBACK_IP}:18443",
            cf_access=False,
            wake_unit="sing-box-cf",
            category="proxy",
            note="悉尼回程代理主通道（必须豁免 Access）",
            source="local",
        ),
    ]
    for r in defaults:
        db.add(r)
    db.commit()
    return db.query(TunnelRoute).order_by(TunnelRoute.category.asc(), TunnelRoute.hostname.asc()).all()


# ---------------------------------------------------------------------------
# Systemd & local port probing helpers
# ---------------------------------------------------------------------------
def _format_uptime(seconds: int) -> str:
    if seconds <= 0:
        return "0m"
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    parts.append(f"{mins}m")
    return " ".join(parts)


def _probe_systemd_unit(unit_name: str) -> Dict[str, Any]:
    if not shutil.which("systemctl"):
        return {
            "unit": unit_name,
            "supported": False,
            "active_state": "non_systemd",
            "sub_state": "non_systemd",
            "pid": 0,
            "memory_mb": None,
            "uptime_sec": 0,
            "uptime_text": "非 systemd 环境",
        }
    try:
        res = subprocess.run(
            [
                "systemctl",
                "show",
                unit_name,
                "--no-pager",
                "--property=ActiveState,SubState,MainPID,MemoryCurrent,ActiveEnterTimestampMonotonic",
            ],
            capture_output=True,
            text=True,
            timeout=2.5,
            check=False,
        )
        props: Dict[str, str] = {}
        for line in (res.stdout or "").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                props[k.strip()] = v.strip()
        active_state = props.get("ActiveState", "unknown")
        sub_state = props.get("SubState", "unknown")
        pid = int(props.get("MainPID", "0") or 0)
        mem_raw = props.get("MemoryCurrent", "")
        mem_mb: Optional[float] = None
        if mem_raw.isdigit():
            val = int(mem_raw)
            if 0 < val < (1 << 60):
                mem_mb = round(val / (1024 * 1024), 1)
        uptime_sec = 0
        mono_raw = props.get("ActiveEnterTimestampMonotonic", "")
        if active_state == "active" and mono_raw.isdigit():
            entered_us = int(mono_raw)
            if entered_us > 0:
                now_us = int(time.monotonic() * 1_000_000)
                if now_us > entered_us:
                    uptime_sec = (now_us - entered_us) // 1_000_000
        return {
            "unit": unit_name,
            "supported": True,
            "active_state": active_state,
            "sub_state": sub_state,
            "pid": pid,
            "memory_mb": mem_mb,
            "uptime_sec": uptime_sec,
            "uptime_text": _format_uptime(uptime_sec) if active_state == "active" else "未运行",
        }
    except Exception:
        return {
            "unit": unit_name,
            "supported": True,
            "active_state": "unknown",
            "sub_state": "unknown",
            "pid": 0,
            "memory_mb": None,
            "uptime_sec": 0,
            "uptime_text": "探测失败",
        }


def _systemctl_action(action: str, unit_name: str) -> Tuple[bool, str]:
    if action not in ("start", "stop", "restart", "reload"):
        return False, "invalid action"
    if not shutil.which("systemctl"):
        return False, "当前环境无 systemd（仅在树莓派 Linux 生效）"
    try:
        res = subprocess.run(
            ["systemctl", action, unit_name],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        if res.returncode == 0:
            return True, "ok"
        err = (res.stderr or res.stdout or "systemctl failed").strip()
        return False, err[:200]
    except Exception as exc:
        return False, str(exc)


def _is_local_probe_host(host: str) -> bool:
    h = (host or "").strip().lower()
    if h in ("localhost", LOOPBACK_IP, "::1"):
        return True
    try:
        ip = ipaddress.ip_address(h)
        return ip.is_loopback or ip.is_private
    except ValueError:
        return False


def _probe_local_port(service_url: str) -> Dict[str, Any]:
    parsed = urllib.parse.urlparse(service_url.strip())
    if parsed.scheme not in ("http", "https", "tcp"):
        return {"probeable": False, "listening": False, "target": service_url}
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if not host or not _is_local_probe_host(host):
        return {"probeable": False, "listening": False, "target": f"{host}:{port}"}
    try:
        with socket.create_connection((host, port), timeout=0.35):
            return {"probeable": True, "listening": True, "target": f"{host}:{port}"}
    except OSError:
        return {"probeable": True, "listening": False, "target": f"{host}:{port}"}


def _probe_wake_state(wake_unit: str) -> Dict[str, str]:
    unit = (wake_unit or "").strip()
    if not unit:
        return {"state": "none", "label": "无联动单元"}
    svc = _probe_systemd_unit(f"{unit}.service")
    if not svc["supported"]:
        return {"state": "non_systemd", "label": "非 systemd"}
    if svc["active_state"] == "active":
        return {"state": "active", "label": "运行中"}
    sock = _probe_systemd_unit(f"{unit}-proxy.socket")
    if sock["active_state"] in ("active", "listening"):
        return {"state": "standby", "label": "待机（按需唤醒）"}
    return {"state": "offline", "label": "离线"}


# ---------------------------------------------------------------------------
# Cloudflare API helpers (Tunnel config & On-Demand DDNS)
# ---------------------------------------------------------------------------
def _cf_api_request(
    method: str,
    path: str,
    api_token: str,
    payload: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    if not api_token:
        raise HTTPException(status_code=400, detail="请先配置 Cloudflare API Token")
    url = f"{CF_API_BASE}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json",
            "User-Agent": "Pi-Stealth-Portal/1.5",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:300]
        raise HTTPException(status_code=502, detail=f"Cloudflare API 错误 ({exc.code}): {err_body}")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Cloudflare API 请求失败: {exc}")
    if not body.get("success"):
        errs = body.get("errors") or []
        msg = errs[0].get("message") if errs else "未知错误"
        raise HTTPException(status_code=502, detail=f"Cloudflare API 返回失败: {msg}")
    return body


def _detect_public_ip(force: bool = False) -> str:
    now = time.time()
    if not force and _exit_ip_cache["ip"] and (now - _exit_ip_cache["fetched_at"] < 180):
        return _exit_ip_cache["ip"]
    for url in ("https://cloudflare.com/cdn-cgi/trace", "https://api.ipify.org"):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Pi-Stealth-Portal/1.5"})
            with urllib.request.urlopen(req, timeout=4) as resp:
                text = resp.read().decode("utf-8", errors="ignore").strip()
            candidate = ""
            if "ip=" in text:
                for line in text.splitlines():
                    if line.startswith("ip="):
                        candidate = line.split("=", 1)[1].strip()
                        break
            else:
                candidate = text.splitlines()[0].strip()
            ipaddress.ip_address(candidate)
            _exit_ip_cache["ip"] = candidate
            _exit_ip_cache["fetched_at"] = now
            return candidate
        except Exception:
            continue
    return _exit_ip_cache["ip"]


def _mask_ip(ip_str: str) -> str:
    if not ip_str:
        return "未探测"
    if "." in ip_str:
        parts = ip_str.split(".")
        if len(parts) == 4:
            return f"{parts[0]}.{parts[1]}.***.***"
    if ":" in ip_str:
        parts = ip_str.split(":")
        return f"{parts[0]}:{parts[1]}:****"
    return "***"


def _ddns_upsert_direct_record(cf_api: Dict[str, Any], proxy_cfg: Dict[str, Any]) -> Tuple[bool, str]:
    zone_id = (cf_api.get("zone_id") or "").strip()
    token = (cf_api.get("api_token") or "").strip()
    domain = (proxy_cfg.get("direct_subdomain") or "").strip()
    if not (zone_id and token and domain):
        return False, "未配置 Zone ID / API Token / 直连子域名，已跳过 DDNS"
    pub_ip = _detect_public_ip(force=True)
    if not pub_ip:
        return False, "无法探测当前悉尼公网 IP"
    record_type = "AAAA" if ":" in pub_ip else "A"
    try:
        listed = _cf_api_request(
            "GET",
            f"/zones/{zone_id}/dns_records?type={record_type}&name={urllib.parse.quote(domain)}",
            token,
        )
        existing = listed.get("result") or []
        payload = {
            "type": record_type,
            "name": domain,
            "content": pub_ip,
            "ttl": 60,
            "proxied": False,
        }
        if existing:
            rec_id = existing[0]["id"]
            _cf_api_request("PUT", f"/zones/{zone_id}/dns_records/{rec_id}", token, payload)
        else:
            created = _cf_api_request("POST", f"/zones/{zone_id}/dns_records", token, payload)
            rec_id = (created.get("result") or {}).get("id", "")
        proxy_cfg["direct_ddns_record_id"] = rec_id
        return True, f"DDNS 已更新为 {_mask_ip(pub_ip)}（DNS Only）"
    except HTTPException as exc:
        return False, str(exc.detail)


def _ddns_delete_direct_record(cf_api: Dict[str, Any], proxy_cfg: Dict[str, Any]) -> Tuple[bool, str]:
    zone_id = (cf_api.get("zone_id") or "").strip()
    token = (cf_api.get("api_token") or "").strip()
    domain = (proxy_cfg.get("direct_subdomain") or "").strip()
    rec_id = (proxy_cfg.get("direct_ddns_record_id") or "").strip()
    if not (zone_id and token):
        return False, "未配置 Cloudflare API，未清理 DNS"
    try:
        if not rec_id and domain:
            listed = _cf_api_request(
                "GET",
                f"/zones/{zone_id}/dns_records?name={urllib.parse.quote(domain)}",
                token,
            )
            existing = listed.get("result") or []
            if existing:
                rec_id = existing[0]["id"]
        if not rec_id:
            return True, "无待清理的直连 DNS 记录"
        _cf_api_request("DELETE", f"/zones/{zone_id}/dns_records/{rec_id}", token)
        proxy_cfg["direct_ddns_record_id"] = ""
        return True, "已清理直连 DNS 记录，隐藏家宽 IP"
    except HTTPException as exc:
        return False, str(exc.detail)


# ---------------------------------------------------------------------------
# sing-box Config & Systemd Unit Generation
# ---------------------------------------------------------------------------
def _build_singbox_cf_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "log": {"level": "warn", "timestamp": True},
        "experimental": {
            "clash_api": {
                "external_controller": f"{LOOPBACK_IP}:{int(cfg.get('clash_api_port', 19090))}",
            }
        },
        "inbounds": [
            {
                "type": "vless",
                "tag": "vless-ws-cf",
                "listen": LOOPBACK_IP,
                "listen_port": int(cfg.get("cf_listen_port", 18443)),
                "users": [{"uuid": cfg["uuid"], "name": "syd-cf"}],
                "transport": {
                    "type": "ws",
                    "path": cfg["ws_path"],
                    "max_early_data": 2048,
                    "early_data_header_name": "Sec-WebSocket-Protocol",
                },
            }
        ],
        "outbounds": [{"type": "direct", "tag": "direct"}],
    }


def _build_singbox_direct_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "log": {"level": "warn", "timestamp": True},
        "inbounds": [
            {
                "type": "vless",
                "tag": "vless-reality-direct",
                "listen": "::",
                "listen_port": int(cfg.get("direct_listen_port", 28443)),
                "users": [
                    {
                        "uuid": cfg["uuid"],
                        "name": "syd-direct",
                        "flow": "xtls-rprx-vision",
                    }
                ],
                "tls": {
                    "enabled": True,
                    "server_name": cfg.get("reality_sni") or "www.apple.com",
                    "reality": {
                        "enabled": True,
                        "handshake": {
                            "server": cfg.get("reality_sni") or "www.apple.com",
                            "server_port": 443,
                        },
                        "private_key": cfg["reality_private_key"],
                        "short_id": [cfg["reality_short_id"]],
                    },
                },
            }
        ],
        "outbounds": [{"type": "direct", "tag": "direct"}],
    }


def _write_singbox_artifacts(cfg: Dict[str, Any]) -> List[str]:
    SINGBOX_DIR.mkdir(parents=True, exist_ok=True)
    cf_json = SINGBOX_DIR / "sing-box-cf.json"
    direct_json = SINGBOX_DIR / "sing-box-direct.json"
    cf_json.write_text(json.dumps(_build_singbox_cf_config(cfg), indent=2), encoding="utf-8")
    direct_json.write_text(json.dumps(_build_singbox_direct_config(cfg), indent=2), encoding="utf-8")

    cf_unit = f"""[Unit]
Description=sing-box Sydney Home Proxy (CF Tunnel VLESS+WS Primary)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/sing-box run -c {cf_json.resolve()}
ExecReload=/bin/kill -HUP $MAINPID
Restart=on-failure
RestartSec=5s
LimitNOFILE=65536
MemoryMax=128M

[Install]
WantedBy=multi-user.target
"""
    direct_unit = f"""[Unit]
Description=sing-box Sydney Home Proxy (On-Demand VLESS+Reality Direct)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/sing-box run -c {direct_json.resolve()}
ExecReload=/bin/kill -HUP $MAINPID
Restart=on-failure
RestartSec=5s
LimitNOFILE=65536
MemoryMax=128M

# Intentionally no WantedBy=multi-user.target so direct channel stays stopped at boot
"""
    cf_svc = SINGBOX_DIR / "sing-box-cf.service"
    direct_svc = SINGBOX_DIR / "sing-box-direct.service"
    cf_svc.write_text(cf_unit, encoding="utf-8")
    direct_svc.write_text(direct_unit, encoding="utf-8")
    return [str(cf_json), str(direct_json), str(cf_svc), str(direct_svc)]


# ---------------------------------------------------------------------------
# Live Traffic & Active Connections (sing-box Clash API on loopback)
# ---------------------------------------------------------------------------
def _query_singbox_runtime_stats(db: Session, cfg: Dict[str, Any]) -> Dict[str, Any]:
    port = int(cfg.get("clash_api_port", 19090))
    active_conns = 0
    raw_rx, raw_tx = 0, 0
    reachable = False
    try:
        req = urllib.request.Request(f"http://{LOOPBACK_IP}:{port}/connections")
        with urllib.request.urlopen(req, timeout=0.6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        reachable = True
        conns = data.get("connections") or []
        active_conns = len(conns)
        raw_rx = int(data.get("downloadTotal") or 0)
        raw_tx = int(data.get("uploadTotal") or 0)
    except Exception:
        pass

    traffic = cfg.setdefault(
        "traffic",
        {
            "today_date": _utc_now().strftime("%Y-%m-%d"),
            "today_rx": 0,
            "today_tx": 0,
            "month_key": _utc_now().strftime("%Y-%m"),
            "month_rx": 0,
            "month_tx": 0,
            "last_raw_rx": 0,
            "last_raw_tx": 0,
        },
    )
    now = _utc_now()
    today_str = now.strftime("%Y-%m-%d")
    month_str = now.strftime("%Y-%m")
    changed = False
    if traffic.get("today_date") != today_str:
        traffic["today_date"] = today_str
        traffic["today_rx"] = 0
        traffic["today_tx"] = 0
        changed = True
    if traffic.get("month_key") != month_str:
        traffic["month_key"] = month_str
        traffic["month_rx"] = 0
        traffic["month_tx"] = 0
        changed = True
    if reachable:
        last_rx = int(traffic.get("last_raw_rx") or 0)
        last_tx = int(traffic.get("last_raw_tx") or 0)
        delta_rx = raw_rx - last_rx if raw_rx >= last_rx else raw_rx
        delta_tx = raw_tx - last_tx if raw_tx >= last_tx else raw_tx
        if delta_rx > 0 or delta_tx > 0:
            traffic["today_rx"] = int(traffic.get("today_rx") or 0) + delta_rx
            traffic["today_tx"] = int(traffic.get("today_tx") or 0) + delta_tx
            traffic["month_rx"] = int(traffic.get("month_rx") or 0) + delta_rx
            traffic["month_tx"] = int(traffic.get("month_tx") or 0) + delta_tx
            traffic["last_raw_rx"] = raw_rx
            traffic["last_raw_tx"] = raw_tx
            changed = True
    if changed:
        _save_setting(db, "proxy_config", cfg)

    return {
        "api_reachable": reachable,
        "active_connections": active_conns,
        "today_rx": int(traffic.get("today_rx") or 0),
        "today_tx": int(traffic.get("today_tx") or 0),
        "month_rx": int(traffic.get("month_rx") or 0),
        "month_tx": int(traffic.get("month_tx") or 0),
    }


# ---------------------------------------------------------------------------
# On-Demand Direct Channel Auto-Stop & Idle Watchdog
# ---------------------------------------------------------------------------
def _stop_direct_internal(db: Session) -> Dict[str, Any]:
    global _direct_watchdog_stop
    with _direct_watchdog_lock:
        if _direct_watchdog_stop is not None:
            _direct_watchdog_stop.set()
            _direct_watchdog_stop = None

    cfg = _get_setting(db, "proxy_config", _default_proxy_config)
    cf_api = _get_setting(db, "cf_api", _default_cf_api)
    ok_svc, svc_msg = _systemctl_action("stop", "sing-box-direct.service")
    cfg["direct_enabled"] = False
    cfg["direct_started_at"] = None
    cfg["direct_expires_at"] = None

    ddns_msg = "未启用 DNS 自动清理"
    if cfg.get("direct_ddns_enabled") and cfg.get("direct_ddns_cleanup_on_stop"):
        _, ddns_msg = _ddns_delete_direct_record(cf_api, cfg)

    _save_setting(db, "proxy_config", cfg)
    return {"ok": True, "service_ok": ok_svc, "service_msg": svc_msg, "ddns_msg": ddns_msg}


def _arm_direct_watchdog(expires_at: datetime, idle_minutes: int) -> None:
    global _direct_watchdog_stop
    with _direct_watchdog_lock:
        if _direct_watchdog_stop is not None:
            _direct_watchdog_stop.set()
        stop_ev = threading.Event()
        _direct_watchdog_stop = stop_ev

    def _loop():
        idle_since: Optional[float] = None
        while not stop_ev.wait(timeout=30.0):
            if _utc_now() >= expires_at:
                db = SessionLocal()
                try:
                    _stop_direct_internal(db)
                finally:
                    db.close()
                return
            if idle_minutes > 0:
                db = SessionLocal()
                try:
                    cfg = _get_setting(db, "proxy_config", _default_proxy_config)
                    if not cfg.get("direct_enabled"):
                        return
                    stats = _query_singbox_runtime_stats(db, cfg)
                    if stats["api_reachable"]:
                        if stats["active_connections"] == 0:
                            if idle_since is None:
                                idle_since = time.time()
                            elif (time.time() - idle_since) >= idle_minutes * 60:
                                _stop_direct_internal(db)
                                return
                        else:
                            idle_since = None
                finally:
                    db.close()

    t = threading.Thread(target=_loop, daemon=True, name="singbox-direct-watchdog")
    t.start()


# ---------------------------------------------------------------------------
# Client Subscription & URI Builders (Clash Mihomo/OpenClash & Shadowrocket)
# ---------------------------------------------------------------------------
def _build_vless_cf_uri(cfg: Dict[str, Any]) -> str:
    host = (cfg.get("cf_preferred_ip") or "").strip() or cfg["cf_subdomain"]
    sni = cfg["cf_subdomain"]
    params = urllib.parse.urlencode(
        {
            "encryption": "none",
            "security": "tls",
            "sni": sni,
            "fp": "chrome",
            "type": "ws",
            "host": sni,
            "path": cfg["ws_path"],
        }
    )
    name = urllib.parse.quote("🇦🇺 悉尼家宽-CF")
    return f"vless://{cfg['uuid']}@{host}:443?{params}#{name}"


def _build_vless_direct_uri(cfg: Dict[str, Any]) -> str:
    host = cfg["direct_subdomain"]
    port = int(cfg.get("direct_public_port", 28443))
    params = urllib.parse.urlencode(
        {
            "encryption": "none",
            "flow": "xtls-rprx-vision",
            "security": "reality",
            "sni": cfg.get("reality_sni") or "www.apple.com",
            "fp": "chrome",
            "pbk": cfg["reality_public_key"],
            "sid": cfg["reality_short_id"],
            "type": "tcp",
        }
    )
    name = urllib.parse.quote("🇦🇺 悉尼家宽-直连")
    return f"vless://{cfg['uuid']}@{host}:{port}?{params}#{name}"


def _build_clash_yaml(cfg: Dict[str, Any]) -> str:
    cf_server = (cfg.get("cf_preferred_ip") or "").strip() or cfg["cf_subdomain"]
    cf_sni = cfg["cf_subdomain"]
    direct_server = cfg["direct_subdomain"]
    direct_port = int(cfg.get("direct_public_port", 28443))
    mode = cfg.get("policy_mode") if cfg.get("policy_mode") in ("select", "fallback", "url-test") else "select"
    direct_first = bool(cfg.get("direct_enabled")) or mode in ("fallback", "url-test")
    order_nodes = (
        ["      - 🇦🇺 悉尼家宽-直连", "      - 🇦🇺 悉尼家宽-CF"]
        if direct_first
        else ["      - 🇦🇺 悉尼家宽-CF", "      - 🇦🇺 悉尼家宽-直连"]
    )
    extra_group_opts = ""
    if mode in ("fallback", "url-test"):
        extra_group_opts = (
            "    url: https://www.gstatic.com/generate_204\n"
            "    interval: 180\n"
        )
        if mode == "url-test":
            extra_group_opts += "    tolerance: 50\n"

    nodes_block = "\n".join(order_nodes)
    return f"""# Pi 5 Sydney Home Proxy — Generated by Pi Stealth Portal
# 规则原则：仅 AI 服务与澳洲本地/银行/政务流量走「🇦🇺 悉尼家宽」，大流量流媒体与下载直连以保护 NBN 上行。

proxies:
  - name: "🇦🇺 悉尼家宽-CF"
    type: vless
    server: "{cf_server}"
    port: 443
    uuid: "{cfg['uuid']}"
    tls: true
    udp: false
    servername: "{cf_sni}"
    client-fingerprint: chrome
    network: ws
    ws-opts:
      path: "{cfg['ws_path']}"
      headers:
        Host: "{cf_sni}"

  - name: "🇦🇺 悉尼家宽-直连"
    type: vless
    server: "{direct_server}"
    port: {direct_port}
    uuid: "{cfg['uuid']}"
    tls: true
    udp: true
    flow: xtls-rprx-vision
    servername: "{cfg.get('reality_sni') or 'www.apple.com'}"
    client-fingerprint: chrome
    reality-opts:
      public-key: "{cfg['reality_public_key']}"
      short-id: "{cfg['reality_short_id']}"

proxy-groups:
  - name: "🇦🇺 悉尼家宽"
    type: {mode}
{extra_group_opts}    proxies:
{nodes_block}

rules:
  # ---- AI 服务 ----
  - DOMAIN-SUFFIX,openai.com,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,chatgpt.com,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,oaistatic.com,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,oaiusercontent.com,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,anthropic.com,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,claude.ai,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,gemini.google.com,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,generativelanguage.googleapis.com,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,aistudio.google.com,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,perplexity.ai,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,cursor.sh,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,poe.com,🇦🇺 悉尼家宽
  # ---- 澳洲银行 / 政务 / 大学 / 本地服务 ----
  - DOMAIN-SUFFIX,commbank.com.au,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,anz.com.au,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,westpac.com.au,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,nab.com.au,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,ing.com.au,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,up.com.au,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,my.gov.au,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,ato.gov.au,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,service.nsw.gov.au,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,gov.au,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,edu.au,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,auspost.com.au,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,seek.com.au,🇦🇺 悉尼家宽
  - DOMAIN-SUFFIX,realestate.com.au,🇦🇺 悉尼家宽
  # ---- 其余常规与流媒体流量默认不走悉尼家宽 ----
  - MATCH,DIRECT
"""


# ---------------------------------------------------------------------------
# Pydantic Schemas
# ---------------------------------------------------------------------------
class RoutePayload(BaseModel):
    hostname: str = Field(..., min_length=3, max_length=160)
    service_url: str = Field(..., min_length=4, max_length=240)
    cf_access: bool = True
    wake_unit: str = Field(default="", max_length=64)
    category: str = Field(default="web", max_length=24)
    note: str = Field(default="", max_length=200)


class CfApiConfigPayload(BaseModel):
    account_id: str = Field(default="", max_length=128)
    tunnel_id: str = Field(default="", max_length=128)
    zone_id: str = Field(default="", max_length=128)
    api_token: str = Field(default="", max_length=256)
    dashboard_url: str = Field(default="https://one.dash.cloudflare.com/", max_length=256)


class ProxyConfigPayload(BaseModel):
    cf_subdomain: str = Field(..., min_length=3, max_length=160)
    cf_preferred_ip: str = Field(default="", max_length=128)
    cf_listen_port: int = Field(default=18443, ge=1024, le=65535)
    ws_path: str = Field(default="/ws", min_length=2, max_length=64)
    direct_subdomain: str = Field(..., min_length=3, max_length=160)
    direct_listen_port: int = Field(default=28443, ge=1024, le=65535)
    direct_public_port: int = Field(default=28443, ge=1024, le=65535)
    reality_sni: str = Field(default="www.apple.com", min_length=3, max_length=128)
    direct_auto_stop_hours: int = Field(default=4, ge=1, le=24)
    direct_idle_minutes: int = Field(default=30, ge=0, le=240)
    direct_ddns_enabled: bool = False
    direct_ddns_cleanup_on_stop: bool = True
    policy_mode: str = Field(default="select", max_length=16)


class DirectStartPayload(BaseModel):
    hours: Optional[int] = Field(default=None, ge=1, le=24)


# ---------------------------------------------------------------------------
# Tab 1 Endpoints: Cloudflare 入口总览
# ---------------------------------------------------------------------------
@router.get("/overview")
def get_tunnel_overview(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    routes = _ensure_default_routes(db)
    cf_api = _get_setting(db, "cf_api", _default_cf_api)
    cf_unit = _probe_systemd_unit("cloudflared.service")

    enriched_routes = []
    for r in routes:
        port_probe = _probe_local_port(r.service_url)
        wake_probe = _probe_wake_state(r.wake_unit or "")
        enriched_routes.append(
            {
                "id": r.id,
                "hostname": r.hostname,
                "service_url": r.service_url,
                "cf_access": r.cf_access,
                "wake_unit": r.wake_unit or "",
                "category": r.category,
                "note": r.note,
                "source": r.source,
                "port_listening": port_probe["listening"],
                "port_probeable": port_probe["probeable"],
                "wake_status": wake_probe,
                "access_warning": (r.category == "proxy" and r.cf_access),
            }
        )

    token = (cf_api.get("api_token") or "").strip()
    return {
        "is_admin": identity.is_admin,
        "binaries": {
            "cloudflared": bool(shutil.which("cloudflared")),
            "sing_box": bool(shutil.which("sing-box")),
        },
        "cloudflared": cf_unit,
        "routes": enriched_routes,
        "cf_api": {
            "configured": bool(cf_api.get("account_id") and cf_api.get("tunnel_id") and token),
            "has_api_token": bool(token),
            "token_hint": f"***{token[-4:]}" if len(token) >= 4 else "",
            "account_id": cf_api.get("account_id", ""),
            "tunnel_id": cf_api.get("tunnel_id", ""),
            "zone_id": cf_api.get("zone_id", ""),
            "dashboard_url": cf_api.get("dashboard_url") or "https://one.dash.cloudflare.com/",
        },
    }


@router.post("/routes")
def create_route(
    body: RoutePayload,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    _require_admin(identity)
    hostname = body.hostname.strip().lower()
    if not HOSTNAME_RE.match(hostname):
        raise HTTPException(status_code=400, detail="域名格式不正确")
    if not UNIT_NAME_RE.match(body.wake_unit.strip()):
        raise HTTPException(status_code=400, detail="联动 systemd 单元名不合法")
    if db.query(TunnelRoute).filter(TunnelRoute.hostname == hostname).first():
        raise HTTPException(status_code=409, detail="该域名路由已存在")
    cat = "proxy" if body.category == "proxy" else "web"
    row = TunnelRoute(
        hostname=hostname,
        service_url=body.service_url.strip(),
        cf_access=body.cf_access,
        wake_unit=body.wake_unit.strip(),
        category=cat,
        note=body.note.strip(),
        source="local",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "hostname": row.hostname}


@router.put("/routes/{route_id}")
def update_route(
    route_id: int,
    body: RoutePayload,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    _require_admin(identity)
    row = db.query(TunnelRoute).filter(TunnelRoute.id == route_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="路由不存在")
    hostname = body.hostname.strip().lower()
    if not HOSTNAME_RE.match(hostname):
        raise HTTPException(status_code=400, detail="域名格式不正确")
    if not UNIT_NAME_RE.match(body.wake_unit.strip()):
        raise HTTPException(status_code=400, detail="联动 systemd 单元名不合法")
    dup = db.query(TunnelRoute).filter(TunnelRoute.hostname == hostname, TunnelRoute.id != route_id).first()
    if dup:
        raise HTTPException(status_code=409, detail="该域名路由已存在")
    row.hostname = hostname
    row.service_url = body.service_url.strip()
    row.cf_access = body.cf_access
    row.wake_unit = body.wake_unit.strip()
    row.category = "proxy" if body.category == "proxy" else "web"
    row.note = body.note.strip()
    db.commit()
    return {"ok": True, "id": row.id}


@router.delete("/routes/{route_id}")
def delete_route(
    route_id: int,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    _require_admin(identity)
    row = db.query(TunnelRoute).filter(TunnelRoute.id == route_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="路由不存在")
    db.delete(row)
    db.commit()
    return {"ok": True}


@router.put("/cf/config")
def save_cf_api_config(
    body: CfApiConfigPayload,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    _require_admin(identity)
    dash = body.dashboard_url.strip() or "https://one.dash.cloudflare.com/"
    parsed = urllib.parse.urlparse(dash)
    if parsed.scheme not in ("https", "http"):
        raise HTTPException(status_code=400, detail="控制台地址必须为 https/http")
    current = _get_setting(db, "cf_api", _default_cf_api)
    current["account_id"] = body.account_id.strip()
    current["tunnel_id"] = body.tunnel_id.strip()
    current["zone_id"] = body.zone_id.strip()
    current["dashboard_url"] = dash
    if body.api_token.strip():
        current["api_token"] = body.api_token.strip()
    _save_setting(db, "cf_api", current)
    return {"ok": True}


@router.post("/cf/sync")
def sync_routes_from_cloudflare(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Pull real ingress routes from Cloudflare Tunnel API into SQLite ledger."""
    _require_access(identity, db)
    _require_admin(identity)
    cf_api = _get_setting(db, "cf_api", _default_cf_api)
    account_id = (cf_api.get("account_id") or "").strip()
    tunnel_id = (cf_api.get("tunnel_id") or "").strip()
    token = (cf_api.get("api_token") or "").strip()
    if not (account_id and tunnel_id and token):
        raise HTTPException(status_code=400, detail="请先填写 Account ID、Tunnel ID 和 API Token")

    data = _cf_api_request(
        "GET",
        f"/accounts/{account_id}/cfd_tunnel/{tunnel_id}/configurations",
        token,
    )
    ingress = (((data.get("result") or {}).get("config") or {}).get("ingress")) or []
    synced = 0
    for rule in ingress:
        host = (rule.get("hostname") or "").strip().lower()
        svc = (rule.get("service") or "").strip()
        if not host or not svc:
            continue
        existing = db.query(TunnelRoute).filter(TunnelRoute.hostname == host).first()
        if existing:
            existing.service_url = svc
            existing.source = "cloudflare"
        else:
            db.add(
                TunnelRoute(
                    hostname=host,
                    service_url=svc,
                    cf_access=True,
                    category="proxy" if "syd-" in host else "web",
                    note="从 Cloudflare Tunnel 同步",
                    source="cloudflare",
                )
            )
        synced += 1
    db.commit()
    return {"ok": True, "synced": synced}


@router.post("/cf/push")
def push_routes_to_cloudflare(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Push SQLite route ledger to Cloudflare Tunnel remote configuration."""
    _require_access(identity, db)
    _require_admin(identity)
    cf_api = _get_setting(db, "cf_api", _default_cf_api)
    account_id = (cf_api.get("account_id") or "").strip()
    tunnel_id = (cf_api.get("tunnel_id") or "").strip()
    token = (cf_api.get("api_token") or "").strip()
    if not (account_id and tunnel_id and token):
        raise HTTPException(status_code=400, detail="请先填写 Account ID、Tunnel ID 和 API Token")

    routes = db.query(TunnelRoute).order_by(TunnelRoute.hostname.asc()).all()
    ingress = [{"hostname": r.hostname, "service": r.service_url} for r in routes]
    ingress.append({"service": "http_status:404"})
    _cf_api_request(
        "PUT",
        f"/accounts/{account_id}/cfd_tunnel/{tunnel_id}/configurations",
        token,
        {"config": {"ingress": ingress}},
    )
    for r in routes:
        r.source = "cloudflare"
    db.commit()
    return {"ok": True, "pushed": len(routes)}


# ---------------------------------------------------------------------------
# Tab 2 Endpoints: 悉尼回程代理 (sing-box)
# ---------------------------------------------------------------------------
@router.get("/proxy")
def get_proxy_state(
    request: Request,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    cfg = _get_setting(db, "proxy_config", _default_proxy_config)
    cf_svc = _probe_systemd_unit("sing-box-cf.service")
    direct_svc = _probe_systemd_unit("sing-box-direct.service")
    stats = _query_singbox_runtime_stats(db, cfg)

    remaining_sec = 0
    if cfg.get("direct_expires_at"):
        try:
            exp = datetime.fromisoformat(cfg["direct_expires_at"])
            rem = int((exp - _utc_now()).total_seconds())
            if rem > 0:
                remaining_sec = rem
            elif cfg.get("direct_enabled"):
                _stop_direct_internal(db)
                cfg = _get_setting(db, "proxy_config", _default_proxy_config)
        except Exception:
            pass

    base_url = str(request.base_url).rstrip("/")
    token = cfg["sub_token"]
    pub_ip = _detect_public_ip(force=False)

    return {
        "is_admin": identity.is_admin,
        "sing_box_installed": bool(shutil.which("sing-box")),
        "sing_box_dir": str(SINGBOX_DIR.resolve()),
        "services": {
            "cf": cf_svc,
            "direct": direct_svc,
        },
        "runtime": {
            "direct_active": bool(cfg.get("direct_enabled")) or direct_svc["active_state"] == "active",
            "direct_remaining_sec": remaining_sec,
            "direct_expires_at": cfg.get("direct_expires_at"),
            "active_connections": stats["active_connections"],
            "api_reachable": stats["api_reachable"],
            "today_rx": stats["today_rx"],
            "today_tx": stats["today_tx"],
            "month_rx": stats["month_rx"],
            "month_tx": stats["month_tx"],
            "masked_exit_ip": _mask_ip(pub_ip),
        },
        "config": {
            "cf_enabled": cfg.get("cf_enabled", True),
            "cf_subdomain": cfg["cf_subdomain"],
            "cf_preferred_ip": cfg.get("cf_preferred_ip", ""),
            "cf_listen_port": cfg.get("cf_listen_port", 18443),
            "ws_path": cfg["ws_path"],
            "uuid": cfg["uuid"] if identity.is_admin else f"{cfg['uuid'][:8]}…",
            "direct_subdomain": cfg["direct_subdomain"],
            "direct_listen_port": cfg.get("direct_listen_port", 28443),
            "direct_public_port": cfg.get("direct_public_port", 28443),
            "reality_sni": cfg.get("reality_sni", "www.apple.com"),
            "reality_public_key": cfg["reality_public_key"],
            "reality_short_id": cfg["reality_short_id"],
            "direct_auto_stop_hours": cfg.get("direct_auto_stop_hours", 4),
            "direct_idle_minutes": cfg.get("direct_idle_minutes", 30),
            "direct_ddns_enabled": bool(cfg.get("direct_ddns_enabled")),
            "direct_ddns_cleanup_on_stop": bool(cfg.get("direct_ddns_cleanup_on_stop", True)),
            "policy_mode": cfg.get("policy_mode", "select"),
        },
        "subscriptions": {
            "clash_url": f"{base_url}/api/tunnel/sub/{token}?format=clash",
            "shadowrocket_url": f"{base_url}/api/tunnel/sub/{token}?format=shadowrocket",
            "uri_url": f"{base_url}/api/tunnel/sub/{token}?format=uri",
            "vless_cf_uri": _build_vless_cf_uri(cfg),
            "vless_direct_uri": _build_vless_direct_uri(cfg),
        },
    }


@router.put("/proxy/config")
def update_proxy_config(
    body: ProxyConfigPayload,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    _require_admin(identity)
    cf_sub = body.cf_subdomain.strip().lower()
    direct_sub = body.direct_subdomain.strip().lower()
    if not HOSTNAME_RE.match(cf_sub) or not HOSTNAME_RE.match(direct_sub):
        raise HTTPException(status_code=400, detail="子域名格式不正确")
    ws_path = body.ws_path.strip()
    if not ws_path.startswith("/"):
        ws_path = "/" + ws_path
    mode = body.policy_mode if body.policy_mode in ("select", "fallback", "url-test") else "select"

    cfg = _get_setting(db, "proxy_config", _default_proxy_config)
    cfg.update(
        {
            "cf_subdomain": cf_sub,
            "cf_preferred_ip": body.cf_preferred_ip.strip(),
            "cf_listen_port": body.cf_listen_port,
            "ws_path": ws_path,
            "direct_subdomain": direct_sub,
            "direct_listen_port": body.direct_listen_port,
            "direct_public_port": body.direct_public_port,
            "reality_sni": body.reality_sni.strip(),
            "direct_auto_stop_hours": body.direct_auto_stop_hours,
            "direct_idle_minutes": body.direct_idle_minutes,
            "direct_ddns_enabled": body.direct_ddns_enabled,
            "direct_ddns_cleanup_on_stop": body.direct_ddns_cleanup_on_stop,
            "policy_mode": mode,
        }
    )
    _save_setting(db, "proxy_config", cfg)
    files = _write_singbox_artifacts(cfg)
    _systemctl_action("reload", "sing-box-cf.service")
    return {"ok": True, "files": files}


@router.post("/proxy/direct/start")
def start_direct_channel(
    body: DirectStartPayload,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    _require_admin(identity)
    cfg = _get_setting(db, "proxy_config", _default_proxy_config)
    cf_api = _get_setting(db, "cf_api", _default_cf_api)

    hours = body.hours or int(cfg.get("direct_auto_stop_hours") or 4)
    now = _utc_now()
    expires = now + timedelta(hours=hours)

    _write_singbox_artifacts(cfg)
    ok_svc, svc_msg = _systemctl_action("start", "sing-box-direct.service")

    ddns_msg = "未启用按需 DDNS"
    if cfg.get("direct_ddns_enabled"):
        _, ddns_msg = _ddns_upsert_direct_record(cf_api, cfg)

    cfg["direct_enabled"] = True
    cfg["direct_started_at"] = now.isoformat()
    cfg["direct_expires_at"] = expires.isoformat()
    _save_setting(db, "proxy_config", cfg)
    _arm_direct_watchdog(expires, int(cfg.get("direct_idle_minutes") or 30))

    return {
        "ok": True,
        "service_ok": ok_svc,
        "service_msg": svc_msg,
        "ddns_msg": ddns_msg,
        "expires_at": expires.isoformat(),
    }


@router.post("/proxy/direct/stop")
def stop_direct_channel(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    _require_admin(identity)
    return _stop_direct_internal(db)


@router.post("/proxy/rotate-credentials")
def rotate_proxy_credentials(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Rotate UUID, WebSocket path, Reality X25519 keypair, and ShortID; regenerate configs & reload."""
    _require_access(identity, db)
    _require_admin(identity)
    cfg = _get_setting(db, "proxy_config", _default_proxy_config)
    priv, pub = _generate_reality_keypair()
    cfg["uuid"] = str(uuid.uuid4())
    cfg["ws_path"] = f"/ws-{secrets.token_hex(6)}"
    cfg["reality_private_key"] = priv
    cfg["reality_public_key"] = pub
    cfg["reality_short_id"] = secrets.token_hex(4)
    _save_setting(db, "proxy_config", cfg)
    _write_singbox_artifacts(cfg)
    _systemctl_action("reload", "sing-box-cf.service")
    if cfg.get("direct_enabled"):
        _systemctl_action("reload", "sing-box-direct.service")
    return {"ok": True, "uuid": cfg["uuid"], "ws_path": cfg["ws_path"], "short_id": cfg["reality_short_id"]}


@router.post("/proxy/rotate-token")
def rotate_subscription_token(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    _require_admin(identity)
    cfg = _get_setting(db, "proxy_config", _default_proxy_config)
    cfg["sub_token"] = secrets.token_urlsafe(32)
    _save_setting(db, "proxy_config", cfg)
    return {"ok": True}


@router.post("/proxy/export-units")
def export_singbox_units(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    _require_admin(identity)
    cfg = _get_setting(db, "proxy_config", _default_proxy_config)
    files = _write_singbox_artifacts(cfg)
    script_path = Path(__file__).with_name("apply_singbox.sh").resolve()
    return {
        "ok": True,
        "files": files,
        "install_cmd": f"sudo bash {script_path}",
    }


# ---------------------------------------------------------------------------
# Private High-Entropy Subscription Endpoint (Token-Auth, Access-Exempt)
# ---------------------------------------------------------------------------
@router.get("/sub/{token}")
def get_proxy_subscription(
    token: str,
    format: str = Query(default="clash", pattern="^(clash|shadowrocket|uri)$"),
    db: Session = Depends(get_db),
):
    svc = db.query(Service).filter(Service.slug == "wireguard-panel").first()
    if svc and not svc.is_enabled:
        raise HTTPException(status_code=404, detail="Not Found")

    cfg = _get_setting(db, "proxy_config", _default_proxy_config)
    expected = cfg.get("sub_token") or ""
    if not expected or not secrets.compare_digest(token, expected):
        raise HTTPException(status_code=404, detail="Not Found")

    if format == "clash":
        yaml_text = _build_clash_yaml(cfg)
        return PlainTextResponse(
            content=yaml_text,
            media_type="text/yaml; charset=utf-8",
            headers={
                "Content-Disposition": 'inline; filename="sydney-home-proxy.yaml"',
                "Profile-Update-Interval": "12",
                "Cache-Control": "no-store",
            },
        )

    uris = f"{_build_vless_cf_uri(cfg)}\n{_build_vless_direct_uri(cfg)}\n"
    if format == "shadowrocket":
        encoded = base64.b64encode(uris.encode("utf-8")).decode("ascii")
        return PlainTextResponse(
            content=encoded,
            media_type="text/plain; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )

    return PlainTextResponse(
        content=uris,
        media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


def render_page(service: Service, identity: CurrentIdentity) -> str:
    html = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    return html.replace("__SERVICE_NAME__", service.name)
