"""Mac Async Media & Indexing Node (12+) — SQLite WAL queue, authenticated Worker HTTP transfer & Photo Delta Sync."""
from __future__ import annotations

import hmac
import ipaddress
import json
import os
import sqlite3
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...config import DATA_DIR, MAC_WORKER_TOKEN, MAX_TRANSCODE_UPLOAD_BYTES, NOTIFY_API_KEY
from ...database import get_db
from ...dependencies import (
    CurrentIdentity,
    ensure_service_access,
    get_current_identity,
    require_admin_or_404,
)
from ...models import Service
from ...upload_utils import stream_request_to_file

router = APIRouter(prefix="/api/transcode", tags=["mac-video-transcode"])

APP_DATA_DIR = DATA_DIR / "mac_video_transcode"
INBOX_DIR = APP_DATA_DIR / "inbox"
OUTPUTS_DIR = APP_DATA_DIR / "outputs"
LEGACY_STATE_FILE = APP_DATA_DIR / "state.json"
TRANSCODE_DB = APP_DATA_DIR / "transcode.db"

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

DEFAULT_CONFIG: Dict[str, Any] = {
    "worker_url": os.getenv("MAC_TRANSCODE_WORKER_URL", "http://macbook.local:8765"),
    "notify_on_done": True,
    "photo_source_dir": "~/Pictures/PortalLibrary",
}

DEFAULT_PHOTO_SYNC: Dict[str, Any] = {
    "indexed_count": 0,
    "pending_count": 0,
    "last_sync_at": "",
    "last_sync_status": "idle",
}


def _require_access(identity: CurrentIdentity, db: Session) -> None:
    ensure_service_access("mac-video-transcode", identity, db)


def _worker_token() -> str:
    return os.getenv("MAC_WORKER_TOKEN", MAC_WORKER_TOKEN).strip()


def _require_worker_or_admin(
    identity: CurrentIdentity,
    db: Session,
    x_worker_token: Optional[str],
    authorization: Optional[str],
) -> None:
    expected = _worker_token()
    provided = (x_worker_token or "").strip()
    if not provided and authorization and authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()
    if expected and provided and hmac.compare_digest(provided, expected):
        return
    if identity.is_admin:
        ensure_service_access("mac-video-transcode", identity, db)
        return
    raise HTTPException(status_code=404, detail="Not Found")


def _get_conn() -> sqlite3.Connection:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    INBOX_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(TRANSCODE_DB), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS transcode_meta (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS transcode_jobs (
            id TEXT PRIMARY KEY,
            source_path TEXT NOT NULL,
            filename TEXT NOT NULL DEFAULT '',
            transfer_mode TEXT NOT NULL DEFAULT 'local',
            preset TEXT NOT NULL,
            preset_label TEXT NOT NULL,
            command TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'queued',
            output_path TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    _migrate_legacy_json_if_needed(conn)
    return conn


def _migrate_legacy_json_if_needed(conn: sqlite3.Connection) -> None:
    has_meta = conn.execute("SELECT 1 FROM transcode_meta LIMIT 1").fetchone()
    if has_meta:
        return

    cfg = dict(DEFAULT_CONFIG)
    photo_sync = dict(DEFAULT_PHOTO_SYNC)
    jobs: List[Dict[str, Any]] = []

    if LEGACY_STATE_FILE.exists():
        try:
            raw = json.loads(LEGACY_STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(raw.get("config"), dict):
                cfg.update(raw["config"])
            if isinstance(raw.get("photo_sync"), dict):
                photo_sync.update(raw["photo_sync"])
            if isinstance(raw.get("jobs"), list):
                jobs = raw["jobs"]
        except Exception:
            pass

    now = datetime.now(timezone.utc).isoformat()
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO transcode_meta (key, value_json) VALUES (?, ?)",
            ("config", json.dumps(cfg, ensure_ascii=False)),
        )
        conn.execute(
            "INSERT OR IGNORE INTO transcode_meta (key, value_json) VALUES (?, ?)",
            ("photo_sync", json.dumps(photo_sync, ensure_ascii=False)),
        )
        for j in jobs:
            if not isinstance(j, dict) or not j.get("id"):
                continue
            src = str(j.get("source_path") or "")
            preset = str(j.get("preset") or "mov_hevc_vt")
            conn.execute(
                """
                INSERT OR IGNORE INTO transcode_jobs
                (id, source_path, filename, transfer_mode, preset, preset_label, command, note, status, output_path, error, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(j["id"]),
                    src,
                    Path(src).name if src else "",
                    "http" if src.startswith(str(INBOX_DIR.resolve())) else "local",
                    preset,
                    str(j.get("preset_label") or PRESETS.get(preset, PRESETS["mov_hevc_vt"])["label"]),
                    str(j.get("command") or ""),
                    str(j.get("note") or ""),
                    str(j.get("status") or "queued"),
                    str(j.get("output_path") or ""),
                    str(j.get("error") or ""),
                    str(j.get("created_at") or now),
                    now,
                ),
            )


def _get_meta(conn: sqlite3.Connection, key: str, default: Dict[str, Any]) -> Dict[str, Any]:
    row = conn.execute("SELECT value_json FROM transcode_meta WHERE key = ?", (key,)).fetchone()
    if not row:
        return dict(default)
    try:
        loaded = json.loads(row["value_json"])
        if isinstance(loaded, dict):
            return {**default, **loaded}
    except Exception:
        pass
    return dict(default)


def _set_meta(conn: sqlite3.Connection, key: str, value: Dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO transcode_meta (key, value_json) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
        (key, json.dumps(value, ensure_ascii=False)),
    )


def _row_to_job(r: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": r["id"],
        "source_path": r["source_path"],
        "filename": r["filename"],
        "transfer_mode": r["transfer_mode"],
        "preset": r["preset"],
        "preset_label": r["preset_label"],
        "command": r["command"],
        "note": r["note"],
        "status": r["status"],
        "output_path": r["output_path"],
        "error": r["error"],
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


def _worker_headers() -> Dict[str, str]:
    headers = {"Content-Type": "application/json"}
    token = _worker_token()
    if token:
        headers["X-Worker-Token"] = token
    return headers


_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")


def _validate_worker_url(raw_url: str) -> str:
    cleaned = raw_url.strip().rstrip("/")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(status_code=400, detail="Worker 地址仅支持 http 或 https 协议")
    if parsed.username or parsed.password:
        raise HTTPException(status_code=400, detail="Worker 地址不允许包含凭据")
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
    raise HTTPException(status_code=400, detail="Worker 地址仅允许本机、局域网私有 IP、Tailscale 或 .local 主机")


def _probe_worker(worker_url: str) -> Dict[str, Any]:
    try:
        safe_url = _validate_worker_url(worker_url)
        url = f"{safe_url}/health"
        req = urllib.request.Request(url, headers=_worker_headers(), method="GET")
        with urllib.request.urlopen(req, timeout=2) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        return {"online": True, "info": data, "error": None}
    except Exception as exc:
        return {"online": False, "info": None, "error": str(exc)}


def _build_ffmpeg_preview(source_path: str, preset_id: str) -> str:
    preset = PRESETS.get(preset_id, PRESETS["mov_hevc_vt"])
    stem = Path(source_path).stem or "output"
    out_name = f"{stem}_{preset_id}{preset['ext']}"
    return f'ffmpeg -y -i "{Path(source_path).name}" {preset["args"]} "{out_name}"'


def _post_worker(worker_url: str, path: str, payload: Dict[str, Any]) -> bool:
    try:
        safe_url = _validate_worker_url(worker_url)
        req = urllib.request.Request(
            f"{safe_url}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers=_worker_headers(),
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
    error: Optional[str] = None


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
    conn = _get_conn()
    try:
        cfg = _get_meta(conn, "config", DEFAULT_CONFIG)
        photo_sync = _get_meta(conn, "photo_sync", DEFAULT_PHOTO_SYNC)
        rows = conn.execute("SELECT * FROM transcode_jobs ORDER BY created_at DESC LIMIT 200").fetchall()
        worker_status = _probe_worker(cfg["worker_url"])
        return {
            "is_admin": identity.is_admin,
            "config": cfg,
            "worker": worker_status,
            "photo_sync": photo_sync,
            "presets": PRESETS,
            "jobs": [_row_to_job(r) for r in rows],
        }
    finally:
        conn.close()


@router.put("/config")
def update_worker_config(
    body: WorkerConfigUpdate,
    identity: CurrentIdentity = Depends(require_admin_or_404),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    conn = _get_conn()
    try:
        cfg = _get_meta(conn, "config", DEFAULT_CONFIG)
        cfg["worker_url"] = _validate_worker_url(body.worker_url)
        cfg["notify_on_done"] = body.notify_on_done
        if body.photo_source_dir is not None:
            cfg["photo_source_dir"] = body.photo_source_dir.strip()
        with conn:
            _set_meta(conn, "config", cfg)
        return {"config": cfg, "worker": _probe_worker(cfg["worker_url"])}
    finally:
        conn.close()


@router.post("/photo-sync/trigger")
def trigger_photo_sync(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    conn = _get_conn()
    try:
        cfg = _get_meta(conn, "config", DEFAULT_CONFIG)
        photo_sync = _get_meta(conn, "photo_sync", DEFAULT_PHOTO_SYNC)
        dispatched = _post_worker(
            cfg["worker_url"],
            "/photo-sync",
            {"source_dir": cfg.get("photo_source_dir", "")},
        )
        photo_sync["last_sync_status"] = "syncing" if dispatched else "queued_offline"
        with conn:
            _set_meta(conn, "photo_sync", photo_sync)
        return {"dispatched": dispatched, "photo_sync": photo_sync}
    finally:
        conn.close()


@router.post("/photo-sync/report")
def report_photo_sync(
    body: PhotoSyncReport,
    x_worker_token: Optional[str] = Header(default=None, alias="X-Worker-Token"),
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_worker_or_admin(identity, db, x_worker_token, authorization)
    conn = _get_conn()
    try:
        cfg = _get_meta(conn, "config", DEFAULT_CONFIG)
        photo_sync = {
            "indexed_count": body.indexed_count,
            "pending_count": body.pending_count,
            "last_sync_at": datetime.now(timezone.utc).isoformat(),
            "last_sync_status": body.last_sync_status,
        }
        with conn:
            _set_meta(conn, "photo_sync", photo_sync)
        if body.last_sync_status == "done" and cfg.get("notify_on_done"):
            _notify_bark_if_configured("相册增量同步完成", f"已索引 {body.indexed_count} 张，待同步 {body.pending_count} 张")
        return {"ok": True, "photo_sync": photo_sync}
    finally:
        conn.close()


def _create_and_dispatch_job(
    source_path: str,
    preset: str,
    note: str,
    transfer_mode: str = "local",
    filename: str = "",
) -> Dict[str, Any]:
    if preset not in PRESETS:
        raise HTTPException(status_code=400, detail="未知转码预设")
    conn = _get_conn()
    try:
        cfg = _get_meta(conn, "config", DEFAULT_CONFIG)
        job_id = uuid.uuid4().hex[:8]
        now = datetime.now(timezone.utc).isoformat()
        clean_src = source_path.strip()
        fname = filename or Path(clean_src).name or f"{job_id}.mp4"
        job = {
            "id": job_id,
            "source_path": clean_src,
            "filename": fname,
            "transfer_mode": transfer_mode,
            "preset": preset,
            "preset_label": PRESETS[preset]["label"],
            "command": _build_ffmpeg_preview(clean_src, preset),
            "note": note.strip(),
            "status": "queued",
            "output_path": "",
            "error": "",
            "created_at": now,
            "updated_at": now,
        }
        with conn:
            conn.execute(
                """
                INSERT INTO transcode_jobs
                (id, source_path, filename, transfer_mode, preset, preset_label, command, note, status, output_path, error, created_at, updated_at)
                VALUES (:id, :source_path, :filename, :transfer_mode, :preset, :preset_label, :command, :note, :status, :output_path, :error, :created_at, :updated_at)
                """,
                job,
            )

        worker_payload: Dict[str, Any] = {
            "id": job_id,
            "preset": preset,
            "filename": fname,
        }
        if transfer_mode == "http":
            worker_payload["download_path"] = f"/api/transcode/worker/jobs/{job_id}/input"
            worker_payload["upload_output_path"] = f"/api/transcode/worker/jobs/{job_id}/output"
        else:
            worker_payload["source_path"] = clean_src

        if _post_worker(cfg["worker_url"], "/jobs", worker_payload):
            with conn:
                conn.execute(
                    "UPDATE transcode_jobs SET status = 'running', updated_at = ? WHERE id = ? AND status = 'queued'",
                    (datetime.now(timezone.utc).isoformat(), job_id),
                )

        row = conn.execute("SELECT * FROM transcode_jobs WHERE id = ?", (job_id,)).fetchone()
        return _row_to_job(row) if row else job
    finally:
        conn.close()


@router.post("/upload")
async def upload_media_for_transcode(
    request: Request,
    filename: str = Query(..., min_length=1),
    preset: str = Query(default="mov_hevc_vt"),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    if preset not in PRESETS:
        raise HTTPException(status_code=400, detail="未知转码预设")
    safe = Path(filename).name
    if not safe or safe in (".", ".."):
        raise HTTPException(status_code=400, detail="文件名无效")
    INBOX_DIR.mkdir(parents=True, exist_ok=True)
    dest = INBOX_DIR / f"{uuid.uuid4().hex[:6]}_{safe}"
    written = await stream_request_to_file(
        request,
        dest,
        max_bytes=MAX_TRANSCODE_UPLOAD_BYTES,
        empty_detail="文件为空",
        too_large_detail=f"单文件不能超过 {MAX_TRANSCODE_UPLOAD_BYTES // (1024 * 1024)} MB",
    )
    return _create_and_dispatch_job(
        source_path=str(dest.resolve()),
        preset=preset,
        note=f"Web 上传 ({round(written / (1024 * 1024), 2)} MB)",
        transfer_mode="http",
        filename=safe,
    )


@router.post("/jobs")
def create_transcode_job(
    body: JobCreate,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    return _create_and_dispatch_job(
        source_path=body.source_path,
        preset=body.preset,
        note=body.note,
        transfer_mode="local",
    )


@router.get("/worker/jobs/{job_id}/input")
def worker_download_job_input(
    job_id: str,
    x_worker_token: Optional[str] = Header(default=None, alias="X-Worker-Token"),
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Allow authenticated Mac Worker to pull a Web-uploaded source file over HTTP."""
    _require_worker_or_admin(identity, db, x_worker_token, authorization)
    conn = _get_conn()
    try:
        row = conn.execute("SELECT * FROM transcode_jobs WHERE id = ?", (job_id,)).fetchone()
        if not row or row["transfer_mode"] != "http":
            raise HTTPException(status_code=404, detail="Job input not found")
        src = Path(row["source_path"]).resolve(strict=False)
        inbox_root = INBOX_DIR.resolve()
        try:
            src.relative_to(inbox_root)
        except ValueError:
            raise HTTPException(status_code=403, detail="Forbidden")
        if not src.is_file():
            raise HTTPException(status_code=404, detail="Input file missing")
        return FileResponse(str(src), filename=row["filename"] or src.name)
    finally:
        conn.close()


@router.post("/worker/jobs/{job_id}/output")
async def worker_upload_job_output(
    job_id: str,
    request: Request,
    x_output_filename: Optional[str] = Header(default=None, alias="X-Output-Filename"),
    x_worker_token: Optional[str] = Header(default=None, alias="X-Worker-Token"),
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Allow authenticated Mac Worker to upload completed transcode output back to Pi."""
    _require_worker_or_admin(identity, db, x_worker_token, authorization)
    conn = _get_conn()
    try:
        row = conn.execute("SELECT * FROM transcode_jobs WHERE id = ?", (job_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Job not found")
        ext = PRESETS.get(row["preset"], PRESETS["mov_hevc_vt"])["ext"]
        decoded_name = urllib.parse.unquote(x_output_filename) if x_output_filename else f"{job_id}_out{ext}"
        safe_out = Path(decoded_name).name
        if not safe_out or safe_out in (".", ".."):
            safe_out = f"{job_id}_out{ext}"
        dest = OUTPUTS_DIR / f"{job_id}_{safe_out}"
        await stream_request_to_file(
            request,
            dest,
            max_bytes=MAX_TRANSCODE_UPLOAD_BYTES,
            empty_detail="输出文件为空",
            too_large_detail="输出文件超过上限",
        )
        return {"ok": True, "output_path": str(dest.resolve())}
    finally:
        conn.close()


@router.post("/worker/jobs/{job_id}/report")
def worker_report_job_status(
    job_id: str,
    body: JobStatusUpdate,
    x_worker_token: Optional[str] = Header(default=None, alias="X-Worker-Token"),
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Callback endpoint for Mac Worker to report transcode completion or failure."""
    _require_worker_or_admin(identity, db, x_worker_token, authorization)
    return _update_job_record(job_id, body)


def _update_job_record(job_id: str, body: JobStatusUpdate) -> Dict[str, Any]:
    conn = _get_conn()
    try:
        row = conn.execute("SELECT * FROM transcode_jobs WHERE id = ?", (job_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Job not found")
        now = datetime.now(timezone.utc).isoformat()
        new_output = body.output_path if body.output_path is not None else row["output_path"]
        new_error = body.error if body.error is not None else row["error"]
        with conn:
            conn.execute(
                "UPDATE transcode_jobs SET status = ?, output_path = ?, error = ?, updated_at = ? WHERE id = ?",
                (body.status, new_output, new_error, now, job_id),
            )
        updated = conn.execute("SELECT * FROM transcode_jobs WHERE id = ?", (job_id,)).fetchone()
        cfg = _get_meta(conn, "config", DEFAULT_CONFIG)
        if body.status == "done" and cfg.get("notify_on_done"):
            _notify_bark_if_configured("Mac 转码完成", f"{row['filename'] or Path(row['source_path']).name} 已完成 ({row['preset_label']})")
        elif body.status == "failed" and cfg.get("notify_on_done"):
            _notify_bark_if_configured("Mac 转码失败", f"{row['filename'] or Path(row['source_path']).name}: {new_error[:120]}")
        return _row_to_job(updated)
    finally:
        conn.close()


@router.patch("/jobs/{job_id}")
def update_transcode_job(
    job_id: str,
    body: JobStatusUpdate,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    return _update_job_record(job_id, body)


@router.get("/jobs/{job_id}/download")
def download_job_output(
    job_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    conn = _get_conn()
    try:
        row = conn.execute("SELECT * FROM transcode_jobs WHERE id = ?", (job_id,)).fetchone()
        if not row or not row["output_path"]:
            raise HTTPException(status_code=404, detail="Output not found")
        out_path = Path(row["output_path"]).resolve(strict=False)
        outputs_root = OUTPUTS_DIR.resolve()
        try:
            out_path.relative_to(outputs_root)
        except ValueError:
            raise HTTPException(status_code=404, detail="Output stored on remote worker node")
        if not out_path.is_file():
            raise HTTPException(status_code=404, detail="Output file missing")
        encoded = urllib.parse.quote(out_path.name)
        return FileResponse(
            str(out_path),
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded}"},
        )
    finally:
        conn.close()


@router.delete("/jobs/{job_id}")
def delete_transcode_job(
    job_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    conn = _get_conn()
    try:
        with conn:
            conn.execute("DELETE FROM transcode_jobs WHERE id = ?", (job_id,))
        return {"ok": True}
    finally:
        conn.close()


def render_page(service: Service, identity: CurrentIdentity) -> str:
    html = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    return html.replace("__SERVICE_NAME__", service.name)
