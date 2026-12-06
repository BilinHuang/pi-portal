"""Private Git (Forgejo/Gitea) status wrapper & NVMe mirror backup console (12+)."""
from __future__ import annotations

import ipaddress
import json
import os
import subprocess
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...config import BASE_DIR, DATA_DIR
from ...database import get_db
from ...dependencies import (
    CurrentIdentity,
    ensure_service_access,
    get_current_identity,
    require_admin_or_404,
)
from ...models import Service

router = APIRouter(prefix="/api/git", tags=["gitea-git"])

APP_DATA_DIR = DATA_DIR / "gitea_git"
MIRRORS_DIR = Path(os.getenv("PORTAL_GIT_MIRRORS_DIR", str(APP_DATA_DIR / "mirrors")))
STATE_FILE = APP_DATA_DIR / "state.json"
TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")

DEFAULT_STATE: Dict[str, Any] = {
    "config": {
        "forgejo_url": os.getenv("FORGEJO_URL", "http://localhost:3000"),
        "public_url": os.getenv("FORGEJO_PUBLIC_URL", ""),
    },
    "mirrors": [],
}


def _require_access(identity: CurrentIdentity, db: Session) -> None:
    ensure_service_access("gitea-git", identity, db)


def _validate_local_service_url(raw_url: str) -> str:
    cleaned = raw_url.strip().rstrip("/")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(status_code=400, detail="请输入有效的 http/https 本地服务地址")
    if parsed.username or parsed.password:
        raise HTTPException(status_code=400, detail="服务地址不允许包含凭据")
    host = parsed.hostname.lower()
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        return cleaned
    try:
        ip = ipaddress.ip_address(host)
        if not (ip.is_unspecified or ip.is_link_local or ip.is_multicast):
            if ip.is_loopback or ip.is_private or (ip.version == 4 and ip in TAILSCALE_NET):
                return cleaned
    except ValueError:
        pass
    raise HTTPException(status_code=400, detail="Forgejo 地址仅允许本机、局域网私有 IP、Tailscale 或 .local 主机")


def _validate_git_remote_url(raw_url: str) -> str:
    cleaned = raw_url.strip()
    if not cleaned or cleaned.startswith("-"):
        raise HTTPException(status_code=400, detail="无效的 Git 远程地址")
    if cleaned.startswith(("https://", "http://")):
        parsed = urllib.parse.urlparse(cleaned)
        host = (parsed.hostname or "").lower()
        if not host:
            raise HTTPException(status_code=400, detail="Git 远程地址缺少主机名")
        if host in ("localhost", "127.0.0.1", "::1"):
            raise HTTPException(status_code=400, detail="镜像远程地址不允许指向本机回环")
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
                raise HTTPException(status_code=400, detail="镜像远程地址不允许指向受限网段")
        except ValueError:
            pass
        return cleaned
    if cleaned.startswith(("git@", "ssh://")):
        return cleaned
    raise HTTPException(status_code=400, detail="请输入有效的 Git 远程地址 (https/http/ssh/git@)")


def _load_state() -> Dict[str, Any]:
    MIRRORS_DIR.mkdir(parents=True, exist_ok=True)
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    initial = json.loads(json.dumps(DEFAULT_STATE))
    STATE_FILE.write_text(json.dumps(initial, ensure_ascii=False, indent=2), encoding="utf-8")
    return initial


def _save_state(state: Dict[str, Any]) -> None:
    MIRRORS_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _probe_forgejo(url: str) -> Dict[str, Any]:
    try:
        safe_url = _validate_local_service_url(url)
        target = f"{safe_url}/api/v1/version"
        with urllib.request.urlopen(urllib.request.Request(target, method="GET"), timeout=2) as resp:
            info = json.loads(resp.read().decode("utf-8", errors="ignore"))
        return {"online": True, "version": info.get("version", "running"), "error": None}
    except Exception as exc:
        return {"online": False, "version": "", "error": str(exc)}


def _read_local_repo_summary(path: Path) -> Dict[str, Any]:
    if not (path / ".git").exists() and not (path / "HEAD").exists():
        return {"exists": False}
    try:
        branch = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=3, check=False,
        ).stdout.strip()
        log_out = subprocess.run(
            ["git", "-C", str(path), "log", "-n", "5", "--pretty=format:%h|%ar|%s"],
            capture_output=True, text=True, timeout=3, check=False,
        ).stdout.strip().splitlines()
        commits = []
        for line in log_out:
            parts = line.split("|", 2)
            if len(parts) == 3:
                commits.append({"sha": parts[0], "ago": parts[1], "subject": parts[2]})
        return {"exists": True, "branch": branch or "HEAD", "commits": commits}
    except Exception:
        return {"exists": False}


class GitConfigUpdate(BaseModel):
    forgejo_url: str = Field(..., min_length=4)
    public_url: str = Field(default="")


class MirrorCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    remote_url: str = Field(..., min_length=4, max_length=300)


@router.get("/state")
def get_git_state(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    forgejo = _probe_forgejo(state["config"]["forgejo_url"])
    portal_summary = _read_local_repo_summary(BASE_DIR)
    return {
        "is_admin": identity.is_admin,
        "config": state["config"],
        "forgejo": forgejo,
        "mirrors_dir": str(MIRRORS_DIR.resolve()),
        "mirrors": state["mirrors"],
        "portal_repo": portal_summary,
    }


@router.put("/config")
def update_git_config(
    body: GitConfigUpdate,
    identity: CurrentIdentity = Depends(require_admin_or_404),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    state["config"]["forgejo_url"] = _validate_local_service_url(body.forgejo_url)
    state["config"]["public_url"] = body.public_url.strip().rstrip("/")
    _save_state(state)
    return {"config": state["config"], "forgejo": _probe_forgejo(state["config"]["forgejo_url"])}


@router.post("/mirrors")
def add_mirror(
    body: MirrorCreate,
    identity: CurrentIdentity = Depends(require_admin_or_404),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    remote_url = _validate_git_remote_url(body.remote_url)
    state = _load_state()
    safe_name = "".join(c for c in body.name.strip() if c.isalnum() or c in ("-", "_", ".")) or uuid.uuid4().hex[:6]
    item = {
        "id": uuid.uuid4().hex[:8],
        "name": safe_name,
        "remote_url": remote_url,
        "local_path": str((MIRRORS_DIR / f"{safe_name}.git").resolve()),
        "last_sync_at": "",
        "last_status": "pending",
    }
    state["mirrors"].insert(0, item)
    _save_state(state)
    return item


@router.post("/mirrors/{mirror_id}/sync")
def sync_mirror(
    mirror_id: str,
    identity: CurrentIdentity = Depends(require_admin_or_404),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    target = next((m for m in state["mirrors"] if m["id"] == mirror_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Mirror not found")
    remote_url = _validate_git_remote_url(target["remote_url"])
    local_path = Path(target["local_path"]).resolve()
    try:
        local_path.relative_to(MIRRORS_DIR.resolve())
    except ValueError:
        raise HTTPException(status_code=403, detail="镜像本地路径超出允许目录")
    try:
        if local_path.exists():
            proc = subprocess.run(
                ["git", "-C", str(local_path), "remote", "update", "--prune"],
                capture_output=True, text=True, timeout=120, check=False,
            )
        else:
            local_path.parent.mkdir(parents=True, exist_ok=True)
            proc = subprocess.run(
                ["git", "clone", "--mirror", "--", remote_url, str(local_path)],
                capture_output=True, text=True, timeout=120, check=False,
            )
        target["last_sync_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        target["last_status"] = "ok" if proc.returncode == 0 else f"error: {(proc.stderr or '')[:120]}"
    except Exception as exc:
        target["last_status"] = f"error: {exc}"
    _save_state(state)
    return target


@router.delete("/mirrors/{mirror_id}")
def delete_mirror(
    mirror_id: str,
    identity: CurrentIdentity = Depends(require_admin_or_404),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    state["mirrors"] = [m for m in state["mirrors"] if m["id"] != mirror_id]
    _save_state(state)
    return {"ok": True}


def render_page(service: Service, identity: CurrentIdentity) -> str:
    html = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    return html.replace("__SERVICE_NAME__", service.name)
