"""Mac Async Media & Indexing Node (12+) — VideoToolbox transcode queue + Photo Delta Sync."""
from __future__ import annotations

import json
import os
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...config import DATA_DIR, NOTIFY_API_KEY
from ...database import get_db
from ...dependencies import CurrentIdentity, can_launch_service, get_current_identity
from ...models import Service

router = APIRouter(prefix="/api/transcode", tags=["mac-video-transcode"])

APP_DATA_DIR = DATA_DIR / "mac_video_transcode"
INBOX_DIR = APP_DATA_DIR / "inbox"
STATE_FILE = APP_DATA_DIR / "state.json"

PRESETS: Dict[str, Dict[str, str]] = {
    "mov_hevc_vt": {
        "label": "录屏 .mov 高效压制 (HEVC VideoToolbox)",
        "ext": ".mp4",
        "args": "-c:v hevc_videotoolbox -q:v 62 -tag:v hvc1 -c:a aac -b:a 128k -movflags +faststart",
    },
    "h264_1080p_vt": {
        "label": "通用 1080p 兼容转码 (H.264 VideoToolbox)",
        "ext": ".mp4",
        "args": "-vf scale=-2:1080 -c:v h264_videotoolbox -b:v 5M -c:a aac -b:a 160k -movflags +faststart",
    },
    "scale_720p_vt": {
        "label": "轻量 720p 缩放 (HEVC VideoToolbox)",
        "ext": ".mp4",
        "args": "-vf scale=-2:720 -c:v hevc_videotoolbox -q:v 58 -tag:v hvc1 -c:a aac -b:a 96k -movflags +faststart",
    },
    "audio_aac": {
        "label": "纯音轨提取 (M4A / AAC)",
        "ext": ".m4a",
        "args": "-vn -c:a aac -b:a 192k",
    },
}

DEFAULT_STATE: Dict[str, Any] = {
    "config": {
        "worker_url": os.getenv("MAC_TRANSCODE_WORKER_URL", "http://macbook.local:8765"),
        "notify_on_done": True,
        "photo_source_dir": "~/Pictures/PortalLibrary",
    },
    "photo_sync": {
        "indexed_count": 0,
        "pending_count": 0,
        "last_sync_at": "",
        "last_sync_status": "idle",
    },
    "jobs": [],
}


def _require_access(identity: CurrentIdentity, db: Session) -> None:
    svc = db.query(Service).filter(Service.slug == "mac-video-transcode").first()
    if svc and not can_launch_service(identity, svc):
        raise HTTPException(status_code=404, detail="Not Found")


def _load_state() -> Dict[str, Any]:
    INBOX_DIR.mkdir(parents=True, exist_ok=True)
    if STATE_FILE.exists():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            data.setdefault("config", dict(DEFAULT_STATE["config"]))
            data["config"].setdefault("photo_source_dir", DEFAULT_STATE["config"]["photo_source_dir"])
            data.setdefault("photo_sync", dict(DEFAULT_STATE["photo_sync"]))
            data.setdefault("jobs", [])
            return data
        except Exception:
            pass
    initial = json.loads(json.dumps(DEFAULT_STATE))
    STATE_FILE.write_text(json.dumps(initial, ensure_ascii=False, indent=2), encoding="utf-8")
    return initial


def _save_state(state: Dict[str, Any]) -> None:
    INBOX_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _probe_worker(worker_url: str) -> Dict[str, Any]:
    url = f"{worker_url.rstrip('/')}/health"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=2) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        return {"online": True, "info": data, "error": None}
    except Exception as exc:
        return {"online": False, "info": None, "error": str(exc)}


def _build_ffmpeg_cmd(source_path: str, preset_id: str) -> str:
    preset = PRESETS.get(preset_id, PRESETS["mov_hevc_vt"])
    stem = Path(source_path).stem or "output"
    out_name = f"{stem}_{preset_id}{preset['ext']}"
    return f'ffmpeg -y -i "{source_path}" {preset["args"]} "{out_name}"'


def _post_worker(worker_url: str, path: str, payload: Dict[str, Any]) -> bool:
    try:
        req = urllib.request.Request(
            f"{worker_url.rstrip('/')}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def _notify_bark_if_configured(title: str, body: str) -> None:
    if not NOTIFY_API_KEY:
        return
    try:
        payload = {
            "source": "mac-video-transcode",
            "title": title,
            "body": body,
            "level": "info",
            "channels": ["bark"],
        }
        req = urllib.request.Request(
            "http://localhost:8000/api/v1/notify",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {NOTIFY_API_KEY}",
            },
            method="POST",
        )
        urllib.request.urlopen(req, timeout=3).close()
    except Exception:
        pass


class WorkerConfigUpdate(BaseModel):
    worker_url: str = Field(..., min_length=4)
    notify_on_done: bool = True
    photo_source_dir: Optional[str] = None


class JobCreate(BaseModel):
    source_path: str = Field(..., min_length=1, max_length=512)
    preset: str = Field(default="mov_hevc_vt")
    note: str = Field(default="", max_length=160)


class JobStatusUpdate(BaseModel):
    status: str = Field(..., pattern="^(queued|running|done|failed|cancelled)$")
    output_path: Optional[str] = None


class PhotoSyncReport(BaseModel):
    indexed_count: int = Field(default=0, ge=0)
    pending_count: int = Field(default=0, ge=0)
    last_sync_status: str = Field(default="done", max_length=40)


@router.get("/state")
def get_transcode_state(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    worker_status = _probe_worker(state["config"]["worker_url"])
    return {
        "config": state["config"],
        "worker": worker_status,
        "photo_sync": state["photo_sync"],
        "presets": PRESETS,
        "jobs": state["jobs"],
    }


@router.put("/config")
def update_worker_config(
    body: WorkerConfigUpdate,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    state["config"]["worker_url"] = body.worker_url.strip().rstrip("/")
    state["config"]["notify_on_done"] = body.notify_on_done
    if body.photo_source_dir is not None:
        state["config"]["photo_source_dir"] = body.photo_source_dir.strip()
    _save_state(state)
    return {"config": state["config"], "worker": _probe_worker(state["config"]["worker_url"])}


@router.post("/photo-sync/trigger")
def trigger_photo_sync(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    dispatched = _post_worker(
        state["config"]["worker_url"],
        "/photo-sync",
        {"source_dir": state["config"].get("photo_source_dir", "")},
    )
    state["photo_sync"]["last_sync_status"] = "syncing" if dispatched else "queued_offline"
    _save_state(state)
    return {"dispatched": dispatched, "photo_sync": state["photo_sync"]}


@router.post("/photo-sync/report")
def report_photo_sync(
    body: PhotoSyncReport,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    state["photo_sync"] = {
        "indexed_count": body.indexed_count,
        "pending_count": body.pending_count,
        "last_sync_at": datetime.now(timezone.utc).isoformat(),
        "last_sync_status": body.last_sync_status,
    }
    _save_state(state)
    if body.last_sync_status == "done" and state["config"].get("notify_on_done"):
        _notify_bark_if_configured("相册增量同步完成", f"已索引 {body.indexed_count} 张，待同步 {body.pending_count} 张")
    return {"ok": True, "photo_sync": state["photo_sync"]}


@router.post("/upload")
async def upload_media_for_transcode(
    request: Request,
    filename: str = Query(..., min_length=1),
    preset: str = Query(default="mov_hevc_vt"),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    raw = await request.body()
    if not raw:
        raise HTTPException(status_code=400, detail="文件为空")
    INBOX_DIR.mkdir(parents=True, exist_ok=True)
    safe = Path(filename).name
    dest = INBOX_DIR / f"{uuid.uuid4().hex[:6]}_{safe}"
    dest.write_bytes(raw)
    return create_transcode_job(
        JobCreate(source_path=str(dest), preset=preset, note=f"Web 上传 ({round(len(raw)/(1024*1024), 2)} MB)"),
        identity=identity,
        db=db,
    )


@router.post("/jobs")
def create_transcode_job(
    body: JobCreate,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    if body.preset not in PRESETS:
        raise HTTPException(status_code=400, detail="未知转码预设")
    state = _load_state()
    job = {
        "id": uuid.uuid4().hex[:8],
        "source_path": body.source_path.strip(),
        "preset": body.preset,
        "preset_label": PRESETS[body.preset]["label"],
        "command": _build_ffmpeg_cmd(body.source_path.strip(), body.preset),
        "note": body.note.strip(),
        "status": "queued",
        "output_path": "",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    if _post_worker(state["config"]["worker_url"], "/jobs", job):
        job["status"] = "running"
    state["jobs"].insert(0, job)
    _save_state(state)
    return job


@router.patch("/jobs/{job_id}")
def update_transcode_job(
    job_id: str,
    body: JobStatusUpdate,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    for j in state["jobs"]:
        if j["id"] == job_id:
            j["status"] = body.status
            if body.output_path is not None:
                j["output_path"] = body.output_path
            _save_state(state)
            if body.status == "done" and state["config"].get("notify_on_done"):
                _notify_bark_if_configured("Mac 转码完成", f"{Path(j['source_path']).name} 已完成 ({j['preset_label']})")
            return j
    raise HTTPException(status_code=404, detail="Job not found")


@router.delete("/jobs/{job_id}")
def delete_transcode_job(
    job_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    state = _load_state()
    state["jobs"] = [j for j in state["jobs"] if j["id"] != job_id]
    _save_state(state)
    return {"ok": True}


def render_page(service: Service, identity: CurrentIdentity) -> str:
    html = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    return html.replace("__SERVICE_NAME__", service.name)
