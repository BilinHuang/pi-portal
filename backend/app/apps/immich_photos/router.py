"""Private Photos (12+) — SQLite WAL + FTS5 hot index, 360px WebP thumbs, 1600px preview, raw original passthrough & Delta Sync."""
from __future__ import annotations

import base64
import hashlib
import io
import os
import sqlite3
import urllib.parse
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...config import DATA_DIR
from ...database import get_db
from ...dependencies import CurrentIdentity, can_launch_service, get_current_identity
from ...models import Service

router = APIRouter(prefix="/api/photos", tags=["immich-photos"])

APP_DATA_DIR = DATA_DIR / "immich_photos"
PHOTOS_ROOT = Path(os.getenv("PORTAL_PHOTOS_DIR", str(APP_DATA_DIR / "uploads")))
THUMBS_DIR = APP_DATA_DIR / "thumbs"
PREVIEWS_DIR = APP_DATA_DIR / "previews"
PHOTOS_DB = APP_DATA_DIR / "photos.db"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".heic", ".dng"}
VIDEO_EXTS = {".mov", ".mp4"}
MAX_UPLOAD_BYTES = 50 * 1024 * 1024

try:
    from PIL import Image, ImageOps  # type: ignore
    HAS_PIL = True
except Exception:
    HAS_PIL = False


def _require_access(identity: CurrentIdentity, db: Session) -> None:
    svc = db.query(Service).filter(Service.slug == "immich-photos").first()
    if svc and not can_launch_service(identity, svc):
        raise HTTPException(status_code=404, detail="Not Found")


def _get_conn() -> sqlite3.Connection:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    PHOTOS_ROOT.mkdir(parents=True, exist_ok=True)
    THUMBS_DIR.mkdir(parents=True, exist_ok=True)
    PREVIEWS_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(PHOTOS_DB))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS photos (
            photo_id TEXT PRIMARY KEY,
            orig_path TEXT NOT NULL,
            rel_path TEXT NOT NULL DEFAULT '',
            filename TEXT NOT NULL,
            album TEXT NOT NULL DEFAULT '默认',
            storage_node TEXT NOT NULL DEFAULT 'pi5',
            taken_at TEXT NOT NULL DEFAULT '',
            gps TEXT NOT NULL DEFAULT '',
            camera_model TEXT NOT NULL DEFAULT '',
            live_video_path TEXT NOT NULL DEFAULT '',
            ocr_text TEXT NOT NULL DEFAULT '',
            ai_caption TEXT NOT NULL DEFAULT '',
            ai_tags TEXT NOT NULL DEFAULT '',
            embedding BLOB,
            size_bytes INTEGER NOT NULL DEFAULT 0,
            thumb_path TEXT NOT NULL DEFAULT '',
            indexed_at TEXT NOT NULL DEFAULT ''
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS photos_fts USING fts5(
            photo_id UNINDEXED,
            filename,
            album,
            taken_at,
            gps,
            ai_caption,
            ai_tags,
            ocr_text
        );
        """
    )
    return conn


def _upsert_fts(conn: sqlite3.Connection, row: Dict[str, Any]) -> None:
    conn.execute("DELETE FROM photos_fts WHERE photo_id = ?", (row["photo_id"],))
    conn.execute(
        """
        INSERT INTO photos_fts (photo_id, filename, album, taken_at, gps, ai_caption, ai_tags, ocr_text)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            row["photo_id"],
            row.get("filename", ""),
            row.get("album", ""),
            row.get("taken_at", ""),
            row.get("gps", ""),
            row.get("ai_caption", ""),
            row.get("ai_tags", ""),
            row.get("ocr_text", ""),
        ),
    )


def _extract_exif_meta(path: Path) -> Dict[str, str]:
    taken = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat(timespec="seconds")
    camera = ""
    if HAS_PIL and path.suffix.lower() in {".jpg", ".jpeg", ".webp"}:
        try:
            with Image.open(path) as img:
                exif = img.getexif()
                raw_dt = exif.get(36867) or exif.get(306)
                if isinstance(raw_dt, str) and len(raw_dt) >= 10:
                    taken = raw_dt.replace(":", "-", 2).replace(" ", "T")
                make = str(exif.get(271) or "").strip()
                model = str(exif.get(272) or "").strip()
                camera = f"{make} {model}".strip()
        except Exception:
            pass
    return {"taken_at": taken, "camera_model": camera}


def _generate_webp(src: Path, dest: Path, max_dim: int, quality: int = 78) -> bool:
    if not HAS_PIL or src.suffix.lower() in {".heic", ".dng"}:
        return False
    try:
        with Image.open(src) as img:
            img = ImageOps.exif_transpose(img)
            img.thumbnail((max_dim, max_dim))
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGB")
            dest.parent.mkdir(parents=True, exist_ok=True)
            img.save(dest, format="WEBP", quality=quality, method=4)
        return True
    except Exception:
        return False


def _scan_local_directory() -> int:
    conn = _get_conn()
    root = PHOTOS_ROOT.resolve()
    files = [p for p in root.rglob("*") if p.is_file() and not p.name.startswith(".")]
    videos_by_stem = {(p.parent, p.stem.lower()): p for p in files if p.suffix.lower() in VIDEO_EXTS}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    added = 0
    for p in files:
        if p.suffix.lower() not in IMAGE_EXTS:
            continue
        rel = str(p.relative_to(root)).replace("\\", "/")
        pid = hashlib.sha1(f"pi5:{rel}".encode("utf-8")).hexdigest()[:16]
        exists = conn.execute("SELECT photo_id FROM photos WHERE photo_id = ?", (pid,)).fetchone()
        if exists:
            continue
        meta = _extract_exif_meta(p)
        parts = p.relative_to(root).parts
        album = parts[0] if len(parts) > 1 else "默认"
        live_vid = videos_by_stem.get((p.parent, p.stem.lower()))
        thumb_file = THUMBS_DIR / f"{pid}.webp"
        thumb_path = str(thumb_file) if _generate_webp(p, thumb_file, 380, 76) else ""
        row = {
            "photo_id": pid,
            "orig_path": str(p),
            "rel_path": rel,
            "filename": p.name,
            "album": album,
            "storage_node": "pi5",
            "taken_at": meta["taken_at"],
            "gps": "",
            "camera_model": meta["camera_model"],
            "live_video_path": str(live_vid) if live_vid else "",
            "ocr_text": "",
            "ai_caption": "",
            "ai_tags": "",
            "size_bytes": p.stat().st_size,
            "thumb_path": thumb_path,
            "indexed_at": now,
        }
        conn.execute(
            """
            INSERT OR REPLACE INTO photos
            (photo_id, orig_path, rel_path, filename, album, storage_node, taken_at, gps,
             camera_model, live_video_path, ocr_text, ai_caption, ai_tags, size_bytes, thumb_path, indexed_at)
            VALUES (:photo_id, :orig_path, :rel_path, :filename, :album, :storage_node, :taken_at, :gps,
                    :camera_model, :live_video_path, :ocr_text, :ai_caption, :ai_tags, :size_bytes, :thumb_path, :indexed_at)
            """,
            row,
        )
        _upsert_fts(conn, row)
        added += 1
    conn.commit()
    conn.close()
    return added


class DeltaSyncPayload(BaseModel):
    photo_id: str = Field(..., min_length=4, max_length=64)
    orig_path: str
    rel_path: str = ""
    filename: str
    album: str = "默认"
    storage_node: str = "macbook"
    taken_at: str = ""
    gps: str = ""
    camera_model: str = ""
    live_video_path: str = ""
    ocr_text: str = ""
    ai_caption: str = ""
    ai_tags: str = ""
    size_bytes: int = 0
    thumb_webp_b64: str = ""
    embedding_b64: str = ""


def _serialize_row(r: sqlite3.Row) -> Dict[str, Any]:
    taken = r["taken_at"] or ""
    return {
        "photo_id": r["photo_id"],
        "filename": r["filename"],
        "album": r["album"],
        "storage_node": r["storage_node"],
        "taken_at": taken,
        "taken_date": taken[:10] if len(taken) >= 10 else "未知日期",
        "month": taken[:7] if len(taken) >= 7 else "",
        "gps": r["gps"],
        "camera_model": r["camera_model"],
        "has_live_photo": bool(r["live_video_path"]),
        "ocr_text": r["ocr_text"],
        "ai_caption": r["ai_caption"],
        "ai_tags": r["ai_tags"],
        "size_kb": round((r["size_bytes"] or 0) / 1024, 1),
        "orig_available": Path(r["orig_path"]).is_file(),
    }


@router.get("")
def list_photos(
    album: str = Query(default="all"),
    month: str = Query(default="all"),
    q: str = Query(default=""),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    _scan_local_directory()
    conn = _get_conn()
    try:
        albums = [r[0] for r in conn.execute("SELECT DISTINCT album FROM photos ORDER BY album")]
        months = [
            r[0]
            for r in conn.execute("SELECT DISTINCT substr(taken_at, 1, 7) AS m FROM photos WHERE length(taken_at) >= 7 ORDER BY m DESC")
        ]
        total = conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0]

        params: List[Any] = []
        where: List[str] = []
        if album != "all":
            where.append("p.album = ?")
            params.append(album)
        if month != "all":
            where.append("substr(p.taken_at, 1, 7) = ?")
            params.append(month)

        ql = q.strip()
        if ql:
            # Track A: SQLite FTS5 zero-load full-text search (fallback to LIKE for CJK substrings)
            tokens = [t for t in ql.split() if t]
            fts_expr = " AND ".join(f'"{t.replace(chr(34), "")}"*' for t in tokens)
            try:
                fts_rows = conn.execute(
                    "SELECT photo_id FROM photos_fts WHERE photos_fts MATCH ? LIMIT 400",
                    (fts_expr,),
                ).fetchall()
                fts_ids = [r[0] for r in fts_rows]
            except Exception:
                fts_ids = []

            if fts_ids:
                placeholders = ",".join("?" for _ in fts_ids)
                where.append(f"p.photo_id IN ({placeholders})")
                params.extend(fts_ids)
            else:
                like = f"%{ql}%"
                where.append(
                    "(p.filename LIKE ? OR p.album LIKE ? OR p.taken_at LIKE ? OR p.gps LIKE ? OR p.ai_caption LIKE ? OR p.ai_tags LIKE ? OR p.ocr_text LIKE ?)"
                )
                params.extend([like] * 7)

        sql = "SELECT p.* FROM photos p"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY p.taken_at DESC, p.filename DESC LIMIT 400"
        rows = conn.execute(sql, params).fetchall()
        return {
            "photos_dir": str(PHOTOS_ROOT.resolve()),
            "webp_thumbs": HAS_PIL,
            "albums": albums,
            "months": months,
            "total": total,
            "items": [_serialize_row(r) for r in rows],
        }
    finally:
        conn.close()


@router.post("/scan")
def rescan_local_photos(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    added = _scan_local_directory()
    return {"ok": True, "added": added}


@router.post("/delta-sync")
def ingest_delta_sync(
    body: DeltaSyncPayload,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Receive incremental photo metadata, 360px WebP thumb & vector BLOB from Mac worker."""
    _require_access(identity, db)
    conn = _get_conn()
    try:
        thumb_path = ""
        if body.thumb_webp_b64:
            thumb_file = THUMBS_DIR / f"{Path(body.photo_id).name}.webp"
            thumb_file.write_bytes(base64.b64decode(body.thumb_webp_b64))
            thumb_path = str(thumb_file)
        emb_blob = base64.b64decode(body.embedding_b64) if body.embedding_b64 else None
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        row = {
            "photo_id": body.photo_id,
            "orig_path": body.orig_path,
            "rel_path": body.rel_path,
            "filename": body.filename,
            "album": body.album or "默认",
            "storage_node": body.storage_node or "macbook",
            "taken_at": body.taken_at,
            "gps": body.gps,
            "camera_model": body.camera_model,
            "live_video_path": body.live_video_path,
            "ocr_text": body.ocr_text,
            "ai_caption": body.ai_caption,
            "ai_tags": body.ai_tags,
            "embedding": emb_blob,
            "size_bytes": body.size_bytes,
            "thumb_path": thumb_path,
            "indexed_at": now,
        }
        conn.execute(
            """
            INSERT OR REPLACE INTO photos
            (photo_id, orig_path, rel_path, filename, album, storage_node, taken_at, gps,
             camera_model, live_video_path, ocr_text, ai_caption, ai_tags, embedding, size_bytes, thumb_path, indexed_at)
            VALUES (:photo_id, :orig_path, :rel_path, :filename, :album, :storage_node, :taken_at, :gps,
                    :camera_model, :live_video_path, :ocr_text, :ai_caption, :ai_tags, :embedding, :size_bytes, :thumb_path, :indexed_at)
            """,
            row,
        )
        _upsert_fts(conn, row)
        conn.commit()
        return {"ok": True, "photo_id": body.photo_id}
    finally:
        conn.close()


@router.post("/upload")
async def upload_photo(
    request: Request,
    filename: str = Query(..., min_length=1),
    album: str = Query(default="默认"),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    raw = await request.body()
    if not raw:
        raise HTTPException(status_code=400, detail="文件内容为空")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="单文件不能超过 50 MB")

    safe_name = Path(filename).name
    ext = Path(safe_name).suffix.lower()
    if ext not in IMAGE_EXTS and ext not in VIDEO_EXTS:
        raise HTTPException(status_code=400, detail=f"不支持的格式: {ext or '未知'}")

    safe_album = Path(album.strip() or "默认").name
    dest_dir = PHOTOS_ROOT / safe_album
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / safe_name
    if dest.exists():
        dest = dest_dir / f"{Path(safe_name).stem}_{uuid.uuid4().hex[:6]}{ext}"
    # Raw byte write — preserves original HEIC/JPG/EXIF untouched
    dest.write_bytes(raw)
    _scan_local_directory()
    return {"ok": True, "filename": dest.name}


def _get_photo_row(photo_id: str) -> sqlite3.Row:
    conn = _get_conn()
    try:
        row = conn.execute("SELECT * FROM photos WHERE photo_id = ?", (photo_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Not Found")
        return row
    finally:
        conn.close()


@router.get("/{photo_id}/thumb")
def get_photo_thumb(
    photo_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    row = _get_photo_row(photo_id)
    if row["thumb_path"] and Path(row["thumb_path"]).is_file():
        return FileResponse(row["thumb_path"], media_type="image/webp")
    orig = Path(row["orig_path"])
    if orig.is_file():
        thumb_file = THUMBS_DIR / f"{photo_id}.webp"
        if _generate_webp(orig, thumb_file, 380, 76):
            return FileResponse(str(thumb_file), media_type="image/webp")
        return FileResponse(str(orig))
    raise HTTPException(status_code=404, detail="Thumbnail not found")


@router.get("/{photo_id}/preview")
def get_photo_preview(
    photo_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Serve 1600px medium-resolution preview for lightbox; falls back to thumb if original node is offline."""
    _require_access(identity, db)
    row = _get_photo_row(photo_id)
    orig = Path(row["orig_path"])
    if orig.is_file():
        prev_file = PREVIEWS_DIR / f"{photo_id}_1600.webp"
        if prev_file.is_file() or _generate_webp(orig, prev_file, 1600, 84):
            return FileResponse(str(prev_file), media_type="image/webp")
        return FileResponse(str(orig))
    if row["thumb_path"] and Path(row["thumb_path"]).is_file():
        return FileResponse(row["thumb_path"], media_type="image/webp")
    raise HTTPException(status_code=503, detail=f"原图所在节点 ({row['storage_node']}) 当前离线")


@router.get("/{photo_id}/original")
def get_photo_original(
    photo_id: str,
    download: bool = Query(default=True),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Zero-reencode raw byte passthrough preserving native HEIC/JPG/DNG/MOV & complete EXIF."""
    _require_access(identity, db)
    row = _get_photo_row(photo_id)
    orig = Path(row["orig_path"])
    if not orig.is_file():
        raise HTTPException(status_code=503, detail=f"原图所在节点 ({row['storage_node']}) 当前离线，暂无法拉取原文件")
    encoded_name = urllib.parse.quote(row["filename"])
    headers = {}
    if download:
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{encoded_name}"
    return FileResponse(str(orig), headers=headers)


@router.get("/{photo_id}/bundle")
def download_live_photo_bundle(
    photo_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Package original still + paired Live Photo .mov with ZIP_STORED (zero re-encoding)."""
    _require_access(identity, db)
    row = _get_photo_row(photo_id)
    orig = Path(row["orig_path"])
    live = Path(row["live_video_path"]) if row["live_video_path"] else None
    if not orig.is_file():
        raise HTTPException(status_code=503, detail=f"原图所在节点 ({row['storage_node']}) 当前离线")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.write(orig, arcname=orig.name)
        if live and live.is_file():
            zf.write(live, arcname=live.name)
    buf.seek(0)
    zip_name = urllib.parse.quote(f"{orig.stem}_live.zip")
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{zip_name}"},
    )


@router.delete("/{photo_id}")
def delete_photo(
    photo_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    conn = _get_conn()
    try:
        row = conn.execute("SELECT orig_path, thumb_path FROM photos WHERE photo_id = ?", (photo_id,)).fetchone()
        if row:
            if row["orig_path"] and str(Path(row["orig_path"]).resolve()).startswith(str(PHOTOS_ROOT.resolve())):
                Path(row["orig_path"]).unlink(missing_ok=True)
            if row["thumb_path"]:
                Path(row["thumb_path"]).unlink(missing_ok=True)
            (PREVIEWS_DIR / f"{photo_id}_1600.webp").unlink(missing_ok=True)
        conn.execute("DELETE FROM photos WHERE photo_id = ?", (photo_id,))
        conn.execute("DELETE FROM photos_fts WHERE photo_id = ?", (photo_id,))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def render_page(service: Service, identity: CurrentIdentity) -> str:
    html = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    return html.replace("__SERVICE_NAME__", service.name)
