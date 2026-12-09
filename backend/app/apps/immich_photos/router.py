"""Private Photos (12+) — SQLite WAL + FTS5 hot index, 360px WebP thumbs, 1600px preview, raw original passthrough & Delta Sync."""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import os
import re
import sqlite3
import urllib.parse
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...config import DATA_DIR, PHOTO_NODE_ROOTS_RAW, PHOTO_SYNC_TOKEN
from ...database import get_db
from ...dependencies import CurrentIdentity, ensure_service_access, get_current_identity
from ...models import Service
from ...upload_utils import stream_request_to_file

router = APIRouter(prefix="/api/photos", tags=["immich-photos"])

APP_DATA_DIR = DATA_DIR / "immich_photos"
PHOTOS_ROOT = Path(os.getenv("PORTAL_PHOTOS_DIR", str(APP_DATA_DIR / "uploads")))
THUMBS_DIR = APP_DATA_DIR / "thumbs"
PREVIEWS_DIR = APP_DATA_DIR / "previews"
PHOTOS_DB = APP_DATA_DIR / "photos.db"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".heic", ".heif", ".dng"}
VIDEO_EXTS = {".mov", ".mp4"}
MEDIA_EXTS = IMAGE_EXTS | VIDEO_EXTS
MAX_UPLOAD_BYTES = 100 * 1024 * 1024
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")

try:
    from PIL import Image, ImageOps  # type: ignore
    HAS_PIL = True
    try:
        import pillow_heif  # type: ignore
        pillow_heif.register_heif_opener()
        HAS_HEIF = True
    except Exception:
        HAS_HEIF = False
except Exception:
    HAS_PIL = False
    HAS_HEIF = False


def _require_access(identity: CurrentIdentity, db: Session) -> None:
    ensure_service_access("immich-photos", identity, db)


def _extract_sync_token(
    x_sync_token: Optional[str],
    authorization: Optional[str],
) -> str:
    if x_sync_token and x_sync_token.strip():
        return x_sync_token.strip()
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def _require_sync_node_auth(
    identity: CurrentIdentity,
    db: Session,
    x_sync_token: Optional[str],
    authorization: Optional[str],
) -> None:
    """Authenticate delta-sync callers via dedicated sync node token (or admin session)."""
    expected = os.getenv("PORTAL_PHOTO_SYNC_TOKEN", PHOTO_SYNC_TOKEN).strip()
    provided = _extract_sync_token(x_sync_token, authorization)
    if expected and provided and hmac.compare_digest(provided, expected):
        return
    if identity.is_admin:
        ensure_service_access("immich-photos", identity, db)
        return
    raise HTTPException(status_code=404, detail="Not Found")


def _get_allowed_roots_for_node(storage_node: str) -> List[Path]:
    """Return resolved allowed media root directories on Pi for a given storage_node."""
    node = (storage_node or "pi5").strip()
    roots: List[Path] = []
    if node == "pi5":
        roots.append(PHOTOS_ROOT.resolve())

    raw = os.getenv("PORTAL_PHOTO_NODE_ROOTS", PHOTO_NODE_ROOTS_RAW).strip()
    if raw:
        parsed_map: Dict[str, List[str]] = {}
        if raw.startswith("{"):
            try:
                loaded = json.loads(raw)
                if isinstance(loaded, dict):
                    for k, v in loaded.items():
                        if isinstance(v, str):
                            parsed_map[str(k)] = [v]
                        elif isinstance(v, list):
                            parsed_map[str(k)] = [str(item) for item in v if item]
            except Exception:
                pass
        else:
            for item in raw.split(","):
                part = item.strip()
                if not part:
                    continue
                if "=" in part:
                    k, v = part.split("=", 1)
                    parsed_map.setdefault(k.strip(), []).append(v.strip())
                else:
                    parsed_map.setdefault("*", []).append(part)

        for candidate in parsed_map.get(node, []) + parsed_map.get("*", []):
            if candidate:
                roots.append(Path(candidate).expanduser().resolve())

    # Deduplicate while preserving order
    unique: List[Path] = []
    seen = set()
    for r in roots:
        if r not in seen:
            seen.add(r)
            unique.append(r)
    return unique


def _resolve_allowed_media_path(
    raw_path: str,
    storage_node: str,
    allowed_exts: set,
    require_exists: bool = True,
) -> Optional[Path]:
    """Resolve raw_path and ensure it lies strictly inside an allowed root for storage_node."""
    if not raw_path or not raw_path.strip():
        return None
    roots = _get_allowed_roots_for_node(storage_node)
    if not roots:
        return None
    try:
        resolved = Path(raw_path).expanduser().resolve(strict=False)
    except Exception:
        return None

    in_allowed_root = False
    for root in roots:
        try:
            resolved.relative_to(root)
            if resolved != root:
                in_allowed_root = True
                break
        except ValueError:
            continue
    if not in_allowed_root:
        return None
    if resolved.suffix.lower() not in allowed_exts:
        return None
    if require_exists and not resolved.is_file():
        return None
    return resolved


def _resolve_allowed_thumb_path(raw_path: str) -> Optional[Path]:
    if not raw_path:
        return None
    try:
        root = THUMBS_DIR.resolve()
        resolved = Path(raw_path).resolve(strict=False)
        resolved.relative_to(root)
        if resolved != root and resolved.is_file():
            return resolved
    except Exception:
        return None
    return None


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


def _parse_iso_timestamp(raw: Optional[str]) -> Optional[float]:
    """Parse an ISO-8601 timestamp string into a POSIX epoch float."""
    if not raw or not raw.strip():
        return None
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def _normalize_exif_dt(raw_dt: Any, offset: Any = None) -> str:
    """Convert EXIF 'YYYY:MM:DD HH:MM:SS' (+ optional offset like '+11:00') to ISO-8601."""
    if not isinstance(raw_dt, str):
        return ""
    cleaned = raw_dt.strip().rstrip("\x00")
    if len(cleaned) < 10:
        return ""
    iso = cleaned.replace(":", "-", 2).replace(" ", "T", 1)
    if isinstance(offset, str):
        off = offset.strip().rstrip("\x00")
        if re.match(r"^[+-]\d{2}:\d{2}$", off) and not re.search(r"([+-]\d{2}:\d{2}|Z)$", iso):
            iso += off
    return iso


def _dms_to_decimal(dms: Any, ref: Any) -> Optional[float]:
    try:
        if not dms or len(dms) != 3:
            return None
        deg = float(dms[0])
        mins = float(dms[1])
        secs = float(dms[2])
        val = deg + mins / 60.0 + secs / 3600.0
        ref_s = str(ref or "").strip().upper()
        if ref_s in ("S", "W"):
            val = -abs(val)
        return round(val, 6)
    except Exception:
        return None


def _extract_exif_meta(path: Path) -> Dict[str, str]:
    """Extract DateTimeOriginal (from ExifIFD), GPS, and camera model across JPG/HEIC/WebP/PNG."""
    fallback_taken = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat(timespec="seconds")
    taken = ""
    camera = ""
    gps = ""
    ext = path.suffix.lower()
    can_open = HAS_PIL and (
        ext in {".jpg", ".jpeg", ".webp", ".png", ".avif"}
        or (HAS_HEIF and ext in {".heic", ".heif"})
    )
    if can_open:
        try:
            with Image.open(path) as img:
                exif = img.getexif()
                if exif:
                    exif_ifd = {}
                    try:
                        exif_ifd = exif.get_ifd(0x8769) or {}
                    except Exception:
                        exif_ifd = {}
                    raw_dt = (
                        exif_ifd.get(36867)  # DateTimeOriginal
                        or exif_ifd.get(36868)  # DateTimeDigitized
                        or exif.get(36867)
                        or exif.get(306)  # DateTime
                    )
                    offset = exif_ifd.get(36881) or exif_ifd.get(36880)
                    taken = _normalize_exif_dt(raw_dt, offset)
                    make = str(exif.get(271) or "").strip().rstrip("\x00")
                    model = str(exif.get(272) or "").strip().rstrip("\x00")
                    if model and make and model.lower().startswith(make.lower()):
                        camera = model
                    else:
                        camera = f"{make} {model}".strip()
                    try:
                        gps_ifd = exif.get_ifd(0x8825) or {}
                        lat = _dms_to_decimal(gps_ifd.get(2), gps_ifd.get(1))
                        lon = _dms_to_decimal(gps_ifd.get(4), gps_ifd.get(3))
                        if lat is not None and lon is not None:
                            gps = f"{lat}, {lon}"
                    except Exception:
                        pass
        except Exception:
            pass
    return {
        "taken_at": taken or fallback_taken,
        "has_exif_date": "1" if taken else "",
        "camera_model": camera,
        "gps": gps,
    }


def _generate_webp(src: Path, dest: Path, max_dim: int, quality: int = 78) -> bool:
    ext = src.suffix.lower()
    if not HAS_PIL or ext == ".dng":
        return False
    if ext in {".heic", ".heif"} and not HAS_HEIF:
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


def _scan_local_directory(refresh_meta: bool = False) -> int:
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
        existing = conn.execute("SELECT * FROM photos WHERE photo_id = ?", (pid,)).fetchone()
        live_vid = videos_by_stem.get((p.parent, p.stem.lower()))
        live_vid_str = str(live_vid) if live_vid else ""
        if existing and not refresh_meta:
            if live_vid_str and not existing["live_video_path"]:
                conn.execute("UPDATE photos SET live_video_path = ? WHERE photo_id = ?", (live_vid_str, pid))
            continue

        meta = _extract_exif_meta(p)
        parts = p.relative_to(root).parts
        album = parts[0] if len(parts) > 1 else "默认"
        thumb_file = THUMBS_DIR / f"{pid}.webp"
        thumb_path = str(thumb_file) if (thumb_file.is_file() or _generate_webp(p, thumb_file, 380, 76)) else ""
        if existing:
            new_taken = meta["taken_at"] if meta["has_exif_date"] else (existing["taken_at"] or meta["taken_at"])
            new_gps = meta["gps"] or existing["gps"]
            new_cam = meta["camera_model"] or existing["camera_model"]
            row = dict(existing)
            row.update({
                "taken_at": new_taken,
                "gps": new_gps,
                "camera_model": new_cam,
                "live_video_path": live_vid_str or existing["live_video_path"],
                "thumb_path": thumb_path or existing["thumb_path"],
                "size_bytes": p.stat().st_size,
                "indexed_at": now,
            })
            conn.execute(
                """
                UPDATE photos
                SET taken_at = :taken_at, gps = :gps, camera_model = :camera_model,
                    live_video_path = :live_video_path, thumb_path = :thumb_path,
                    size_bytes = :size_bytes, indexed_at = :indexed_at
                WHERE photo_id = :photo_id
                """,
                row,
            )
            _upsert_fts(conn, row)
            continue

        row = {
            "photo_id": pid,
            "orig_path": str(p),
            "rel_path": rel,
            "filename": p.name,
            "album": album,
            "storage_node": "pi5",
            "taken_at": meta["taken_at"],
            "gps": meta["gps"],
            "camera_model": meta["camera_model"],
            "live_video_path": live_vid_str,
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
    orig = _resolve_allowed_media_path(r["orig_path"], r["storage_node"], MEDIA_EXTS, require_exists=True)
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
        "orig_available": orig is not None,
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
    refresh_meta: bool = Query(default=False),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    added = _scan_local_directory(refresh_meta=refresh_meta)
    return {"ok": True, "added": added, "refreshed": refresh_meta, "heif_supported": HAS_HEIF}


@router.post("/delta-sync")
def ingest_delta_sync(
    body: DeltaSyncPayload,
    x_sync_token: Optional[str] = Header(default=None, alias="X-Sync-Token"),
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Receive incremental photo metadata, 360px WebP thumb & vector BLOB from authenticated sync node."""
    _require_sync_node_auth(identity, db, x_sync_token, authorization)
    if not SAFE_ID_RE.match(body.photo_id):
        raise HTTPException(status_code=400, detail="photo_id 格式无效")

    node = (body.storage_node or "macbook").strip()
    allowed_roots = _get_allowed_roots_for_node(node)
    if allowed_roots:
        if _resolve_allowed_media_path(body.orig_path, node, MEDIA_EXTS, require_exists=False) is None:
            raise HTTPException(status_code=403, detail="原图路径超出该节点允许的媒体根目录")
        if body.live_video_path and _resolve_allowed_media_path(body.live_video_path, node, VIDEO_EXTS, require_exists=False) is None:
            raise HTTPException(status_code=403, detail="Live Photo 视频路径超出该节点允许的媒体根目录")
    elif node == "pi5":
        raise HTTPException(status_code=403, detail="原图路径超出本地媒体根目录")

    conn = _get_conn()
    try:
        thumb_path = ""
        if body.thumb_webp_b64:
            thumb_file = THUMBS_DIR / f"{body.photo_id}.webp"
            thumb_file.write_bytes(base64.b64decode(body.thumb_webp_b64))
            thumb_path = str(thumb_file)
        emb_blob = base64.b64decode(body.embedding_b64) if body.embedding_b64 else None
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        row = {
            "photo_id": body.photo_id,
            "orig_path": body.orig_path,
            "rel_path": body.rel_path,
            "filename": Path(body.filename).name or body.photo_id,
            "album": body.album or "默认",
            "storage_node": node,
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
    taken_at: Optional[str] = Query(default=None),
    gps: Optional[str] = Query(default=None),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    safe_name = Path(filename).name
    ext = Path(safe_name).suffix.lower()
    if ext not in IMAGE_EXTS and ext not in VIDEO_EXTS:
        raise HTTPException(status_code=400, detail=f"不支持的格式: {ext or '未知'}")

    safe_album = Path(album.strip() or "默认").name
    if safe_album in (".", ".."):
        safe_album = "默认"
    dest_dir = PHOTOS_ROOT / safe_album
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / safe_name
    if dest.exists():
        dest = dest_dir / f"{Path(safe_name).stem}_{uuid.uuid4().hex[:6]}{ext}"

    # Streamed raw byte write — enforces 100 MB cap without buffering entire file in RAM
    await stream_request_to_file(
        request,
        dest,
        max_bytes=MAX_UPLOAD_BYTES,
        empty_detail="文件内容为空",
        too_large_detail="单文件不能超过 100 MB",
    )

    # Preserve client-supplied original timestamp on filesystem mtime as fallback
    client_ts = _parse_iso_timestamp(taken_at)
    if client_ts is not None:
        try:
            os.utime(dest, (client_ts, client_ts))
        except Exception:
            pass

    _scan_local_directory()

    # Backfill client-supplied taken_at (when EXIF lacked it) and GPS if provided
    resolved_taken_at = ""
    photo_id = ""
    if ext in IMAGE_EXTS:
        rel = str(dest.resolve().relative_to(PHOTOS_ROOT.resolve())).replace("\\", "/")
        photo_id = hashlib.sha1(f"pi5:{rel}".encode("utf-8")).hexdigest()[:16]
        meta = _extract_exif_meta(dest)
        conn = _get_conn()
        try:
            row = conn.execute("SELECT * FROM photos WHERE photo_id = ?", (photo_id,)).fetchone()
            if row:
                updates: Dict[str, Any] = {}
                if not meta["has_exif_date"] and taken_at and client_ts is not None:
                    updates["taken_at"] = taken_at.strip()
                if not row["gps"] and gps and gps.strip():
                    updates["gps"] = gps.strip()
                if updates:
                    merged = dict(row)
                    merged.update(updates)
                    conn.execute(
                        "UPDATE photos SET taken_at = :taken_at, gps = :gps WHERE photo_id = :photo_id",
                        merged,
                    )
                    _upsert_fts(conn, merged)
                    conn.commit()
                    resolved_taken_at = merged["taken_at"]
                else:
                    resolved_taken_at = row["taken_at"]
        finally:
            conn.close()

    return {"ok": True, "photo_id": photo_id, "filename": dest.name, "taken_at": resolved_taken_at}


def _get_photo_row(photo_id: str) -> sqlite3.Row:
    if not SAFE_ID_RE.match(photo_id):
        raise HTTPException(status_code=404, detail="Not Found")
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
    thumb = _resolve_allowed_thumb_path(row["thumb_path"])
    if thumb:
        return FileResponse(str(thumb), media_type="image/webp")
    orig = _resolve_allowed_media_path(row["orig_path"], row["storage_node"], MEDIA_EXTS, require_exists=True)
    if orig:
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
    orig = _resolve_allowed_media_path(row["orig_path"], row["storage_node"], MEDIA_EXTS, require_exists=True)
    if orig:
        prev_file = PREVIEWS_DIR / f"{photo_id}_1600.webp"
        if prev_file.is_file() or _generate_webp(orig, prev_file, 1600, 84):
            return FileResponse(str(prev_file), media_type="image/webp")
        return FileResponse(str(orig))
    thumb = _resolve_allowed_thumb_path(row["thumb_path"])
    if thumb:
        return FileResponse(str(thumb), media_type="image/webp")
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
    orig = _resolve_allowed_media_path(row["orig_path"], row["storage_node"], MEDIA_EXTS, require_exists=True)
    if not orig:
        raise HTTPException(status_code=503, detail=f"原图所在节点 ({row['storage_node']}) 当前离线或路径不在允许范围内")
    encoded_name = urllib.parse.quote(row["filename"])
    headers = {}
    if download:
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{encoded_name}"
    return FileResponse(str(orig), headers=headers)


@router.get("/{photo_id}/live-video")
def get_photo_live_video(
    photo_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Stream paired Live Photo .mov directly so native iOS clients can reconstruct a Live Photo via PhotoKit."""
    _require_access(identity, db)
    row = _get_photo_row(photo_id)
    if not row["live_video_path"]:
        raise HTTPException(status_code=404, detail="该照片无配对实况视频")
    live = _resolve_allowed_media_path(row["live_video_path"], row["storage_node"], VIDEO_EXTS, require_exists=True)
    if not live:
        raise HTTPException(status_code=503, detail=f"实况视频所在节点 ({row['storage_node']}) 当前离线")
    encoded_name = urllib.parse.quote(live.name)
    return FileResponse(
        str(live),
        media_type="video/quicktime" if live.suffix.lower() == ".mov" else "video/mp4",
        headers={"Content-Disposition": f"inline; filename*=UTF-8''{encoded_name}"},
    )


@router.get("/{photo_id}/bundle")
def download_live_photo_bundle(
    photo_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Package original still + paired Live Photo .mov with ZIP_STORED (zero re-encoding)."""
    _require_access(identity, db)
    row = _get_photo_row(photo_id)
    orig = _resolve_allowed_media_path(row["orig_path"], row["storage_node"], MEDIA_EXTS, require_exists=True)
    live = (
        _resolve_allowed_media_path(row["live_video_path"], row["storage_node"], VIDEO_EXTS, require_exists=True)
        if row["live_video_path"]
        else None
    )
    if not orig:
        raise HTTPException(status_code=503, detail=f"原图所在节点 ({row['storage_node']}) 当前离线或路径不在允许范围内")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.write(orig, arcname=orig.name)
        if live:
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
    if not SAFE_ID_RE.match(photo_id):
        raise HTTPException(status_code=404, detail="Not Found")
    conn = _get_conn()
    try:
        row = conn.execute("SELECT orig_path, thumb_path, storage_node FROM photos WHERE photo_id = ?", (photo_id,)).fetchone()
        if row:
            if row["storage_node"] == "pi5":
                orig = _resolve_allowed_media_path(row["orig_path"], "pi5", MEDIA_EXTS, require_exists=True)
                if orig:
                    orig.unlink(missing_ok=True)
            thumb = _resolve_allowed_thumb_path(row["thumb_path"])
            if thumb:
                thumb.unlink(missing_ok=True)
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
