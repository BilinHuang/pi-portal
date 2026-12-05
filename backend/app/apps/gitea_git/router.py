"""Private Git (Forgejo/Gitea) status wrapper & NVMe mirror backup console (12+)."""
from __future__ import annotations

import json
import os
import subprocess
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...config import BASE_DIR, DATA_DIR
from ...database import get_db
from ...dependencies import CurrentIdentity, can_launch_service, get_current_identity
from ...models import Service

router = APIRouter(prefix="/api/git", tags=["gitea-git"])

APP_DATA_DIR = DATA_DIR / "gitea_git"
MIRRORS_DIR = Path(os.getenv("PORTAL_GIT_MIRRORS_DIR", str(APP_DATA_DIR / "mirrors")))
STATE_FILE = APP_DATA_DIR / "state.json"

DEFAULT_STATE: Dict[str, Any] = {
    "config": {
        "forgejo_url": os.getenv("FORGEJO_URL", "http://localhost:3000"),
        "public_url": os.getenv("FORGEJO_PUBLIC_URL", ""),
    },
    "mirrors": [],
}


def _require_access(identity: CurrentIdentity, db: Session) -> None:
    svc = db.query(Service).filter(Service.slug == "gitea-git").first()
    if svc and not can_launch_service(identity, svc):
        raise HTTPException(status_code=404, detail="Not Found")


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
    target = f"{url.rstrip('/')}/api/v1/version"
    try:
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
        "config": state["config"],
        "forgejo": forgejo,
        "mirrors_dir": str(MIRRORS_DIR.resolve()),
        "mirrors": state["mirrors"],
        "portal_repo": portal_summary,
    }


@router.put("/config")
def update_git_config(
    body: GitConfigUpdate,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    state["config"]["forgejo_url"] = body.forgejo_url.strip().rstrip("/")
    state["config"]["public_url"] = body.public_url.strip().rstrip("/")
    _save_state(state)
    return {"config": state["config"], "forgejo": _probe_forgejo(state["config"]["forgejo_url"])}


@router.post("/mirrors")
def add_mirror(
    body: MirrorCreate,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    if not body.remote_url.strip().startswith(("https://", "http://", "git@", "ssh://")):
        raise HTTPException(status_code=400, detail="请输入有效的 Git 远程地址")
    state = _load_state()
    safe_name = "".join(c for c in body.name.strip() if c.isalnum() or c in ("-", "_", ".")) or uuid.uuid4().hex[:6]
    item = {
        "id": uuid.uuid4().hex[:8],
        "name": safe_name,
        "remote_url": body.remote_url.strip(),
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
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    target = next((m for m in state["mirrors"] if m["id"] == mirror_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Mirror not found")
    local_path = Path(target["local_path"])
    try:
        if local_path.exists():
            proc = subprocess.run(
                ["git", "-C", str(local_path), "remote", "update", "--prune"],
                capture_output=True, text=True, timeout=120, check=False,
            )
        else:
            local_path.parent.mkdir(parents=True, exist_ok=True)
            proc = subprocess.run(
                ["git", "clone", "--mirror", target["remote_url"], str(local_path)],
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
    identity: CurrentIdentity = Depends(get_current_identity),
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
