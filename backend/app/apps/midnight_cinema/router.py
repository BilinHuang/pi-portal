"""Midnight Cinema (18+) — HTTP Range direct-play streamer, VTT/SRT subtitles & SQLite WAL progress."""
from __future__ import annotations

import mimetypes
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional, Tuple

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...config import DATA_DIR
from ...database import get_db
from ...dependencies import CurrentIdentity, ensure_service_access, get_current_identity
from ...models import Service

router = APIRouter(prefix="/api/cinema", tags=["midnight-cinema"])

APP_DATA_DIR = DATA_DIR / "midnight_cinema"
MEDIA_ROOT = Path(os.getenv("PORTAL_MEDIA_DIR", str(APP_DATA_DIR / "media")))
PROGRESS_DB = APP_DATA_DIR / "progress.db"
VIDEO_EXTS = {".mp4", ".m4v", ".mov", ".webm", ".mkv"}
SUB_EXTS = {".vtt", ".srt"}
CHUNK_SIZE = 1024 * 1024  # 1 MB streaming chunks
RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def _require_access(identity: CurrentIdentity, db: Session) -> None:
    ensure_service_access("midnight-cinema", identity, db)


def _get_conn() -> sqlite3.Connection:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    MEDIA_ROOT.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(PROGRESS_DB))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS playback_progress (
            user_key TEXT NOT NULL,
            rel_path TEXT NOT NULL,
            position_sec REAL NOT NULL DEFAULT 0,
            duration_sec REAL NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (user_key, rel_path)
        )
        """
    )
    return conn


def _user_key(identity: CurrentIdentity) -> str:
    return identity.user.username if identity.user else "guest"


def _safe_resolve(rel_path: str, allowed_exts: set) -> Path:
    root = MEDIA_ROOT.resolve()
    target = (root / rel_path.lstrip("/\\")).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise HTTPException(status_code=404, detail="Not Found")
    if target == root or not target.is_file() or target.suffix.lower() not in allowed_exts:
        raise HTTPException(status_code=404, detail="Not Found")
    return target


def _parse_byte_range(range_header: str, file_size: int) -> Tuple[int, int]:
    """Parse a single HTTP byte range (RFC 9110) supporting start-end, start-, and -suffix."""
    def _raise_416() -> None:
        raise HTTPException(
            status_code=416,
            detail="Requested Range Not Satisfiable",
            headers={"Content-Range": f"bytes */{file_size}"},
        )

    if file_size <= 0:
        _raise_416()

    spec = range_header.strip()
    if "," in spec:
        spec = spec.split(",", 1)[0].strip()

    match = RANGE_RE.match(spec)
    if not match:
        _raise_416()

    s_part, e_part = match.group(1), match.group(2)
    if not s_part and not e_part:
        _raise_416()

    if not s_part:
        # Suffix range: bytes=-N (last N bytes)
        suffix_len = int(e_part)
        if suffix_len <= 0:
            _raise_416()
        start = max(0, file_size - suffix_len)
        end = file_size - 1
        return start, end

    start = int(s_part)
    if start >= file_size:
        _raise_416()

    if not e_part:
        # Open-ended range: bytes=start-
        return start, file_size - 1

    end = int(e_part)
    if start > end:
        _raise_416()
    return start, min(end, file_size - 1)


def _srt_to_vtt(srt_text: str) -> str:
    body = srt_text.replace("\r\n", "\n").replace("\r", "\n")
    body = re.sub(r"(\d{2}:\d{2}:\d{2}),(\d{3})", r"\1.\2", body)
    return "WEBVTT\n\n" + body.strip() + "\n"


class ProgressUpdate(BaseModel):
    rel_path: str = Field(..., min_length=1)
    position_sec: float = Field(..., ge=0)
    duration_sec: float = Field(default=0, ge=0)


@router.get("/library")
def list_media_library(
    q: str = Query(default=""),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    MEDIA_ROOT.mkdir(parents=True, exist_ok=True)
    root = MEDIA_ROOT.resolve()

    conn = _get_conn()
    try:
        prog_rows = conn.execute(
            "SELECT rel_path, position_sec, duration_sec, updated_at FROM playback_progress WHERE user_key = ?",
            (_user_key(identity),),
        ).fetchall()
        prog_map = {r["rel_path"]: dict(r) for r in prog_rows}
    finally:
        conn.close()

    all_files = [p for p in sorted(root.rglob("*")) if p.is_file() and not p.name.startswith(".")]
    subs_by_stem: Dict[tuple, List[str]] = {}
    for p in all_files:
        if p.suffix.lower() in SUB_EXTS:
            key = (p.parent, p.stem.split(".")[0].lower())
            subs_by_stem.setdefault(key, []).append(str(p.relative_to(root)).replace("\\", "/"))

    ql = q.strip().lower()
    items: List[Dict[str, Any]] = []
    for p in all_files:
        if p.suffix.lower() not in VIDEO_EXTS:
            continue
        rel = str(p.relative_to(root)).replace("\\", "/")
        folder = p.parent.name if p.parent != root else "默认片库"
        if ql and ql not in (p.stem + " " + folder).lower():
            continue
        prog = prog_map.get(rel, {})
        sub_list = subs_by_stem.get((p.parent, p.stem.lower()), [])
        items.append(
            {
                "title": p.stem,
                "filename": p.name,
                "folder": folder,
                "rel_path": rel,
                "size_mb": round(p.stat().st_size / (1024 * 1024), 1),
                "ext": p.suffix.lower().lstrip("."),
                "subtitles": sub_list,
                "position_sec": prog.get("position_sec", 0),
                "duration_sec": prog.get("duration_sec", 0),
            }
        )
    return {"media_dir": str(root), "items": items}


@router.get("/stream")
def stream_video_range(
    path: str = Query(...),
    range_header: Optional[str] = Header(default=None, alias="Range"),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """HTTP Range (206 Partial Content) direct-play video stream (< 20 MB RAM)."""
    _require_access(identity, db)
    target = _safe_resolve(path, VIDEO_EXTS)
    file_size = target.stat().st_size
    media_type = mimetypes.guess_type(target.name)[0] or "video/mp4"

    headers = {"Accept-Ranges": "bytes"}
    if range_header:
        start, end = _parse_byte_range(range_header, file_size)
        status_code = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
        content_length = end - start + 1
    else:
        start = 0
        status_code = 200
        content_length = file_size

    headers["Content-Length"] = str(content_length)

    def _iter_file() -> Generator[bytes, None, None]:
        if content_length <= 0:
            return
        with target.open("rb") as fh:
            fh.seek(start)
            remaining = content_length
            while remaining > 0:
                chunk = fh.read(min(CHUNK_SIZE, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    return StreamingResponse(_iter_file(), status_code=status_code, media_type=media_type, headers=headers)


@router.get("/subtitle")
def get_subtitle_vtt(
    path: str = Query(...),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Serve .vtt directly or convert .srt to WebVTT on the fly."""
    _require_access(identity, db)
    target = _safe_resolve(path, SUB_EXTS)
    text = target.read_text(encoding="utf-8", errors="replace")
    if target.suffix.lower() == ".srt":
        text = _srt_to_vtt(text)
    return PlainTextResponse(text, media_type="text/vtt; charset=utf-8")


@router.put("/progress")
def save_playback_progress(
    body: ProgressUpdate,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    conn = _get_conn()
    try:
        conn.execute(
            """
            INSERT INTO playback_progress (user_key, rel_path, position_sec, duration_sec, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_key, rel_path) DO UPDATE SET
              position_sec = excluded.position_sec,
              duration_sec = excluded.duration_sec,
              updated_at = excluded.updated_at
            """,
            (
                _user_key(identity),
                body.rel_path,
                body.position_sec,
                body.duration_sec,
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
            ),
        )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def render_page(service: Service, identity: CurrentIdentity) -> str:
    html = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    return html.replace("__SERVICE_NAME__", service.name)
