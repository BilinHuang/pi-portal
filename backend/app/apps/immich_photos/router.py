"""Private Photos (12+) — low-memory NVMe directory scanner, WebP thumbnails & EXIF timeline."""
from __future__ import annotations

import hashlib
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from ...config import DATA_DIR
from ...database import get_db
from ...dependencies import CurrentIdentity, can_launch_service, get_current_identity
from ...models import Service

router = APIRouter(prefix="/api/photos", tags=["immich-photos"])

APP_DATA_DIR = DATA_DIR / "immich_photos"
PHOTOS_ROOT = Path(os.getenv("PORTAL_PHOTOS_DIR", str(APP_DATA_DIR / "uploads")))
THUMBS_DIR = APP_DATA_DIR / "thumbs"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif"}
MAX_UPLOAD_BYTES = 30 * 1024 * 1024

try:
    from PIL import Image, ImageOps  # type: ignore
    HAS_PIL = True
except Exception:
    HAS_PIL = False


def _require_access(identity: CurrentIdentity, db: Session) -> None:
    svc = db.query(Service).filter(Service.slug == "immich-photos").first()
    if svc and not can_launch_service(identity, svc):
        raise HTTPException(status_code=404, detail="Not Found")


def _safe_resolve(rel_path: str) -> Path:
    root = PHOTOS_ROOT.resolve()
    target = (root / rel_path.lstrip("/\\")).resolve()
    if target != root and not str(target).startswith(str(root) + "/"):
        raise HTTPException(status_code=404, detail="Not Found")
    if not target.is_file() or target.suffix.lower() not in IMAGE_EXTS:
        raise HTTPException(status_code=404, detail="Not Found")
    return target


def _extract_taken_date(path: Path) -> str:
    """Return YYYY-MM-DD from EXIF DateTimeOriginal when available, else file mtime."""
    if HAS_PIL and path.suffix.lower() in {".jpg", ".jpeg", ".webp"}:
        try:
            with Image.open(path) as img:
                exif = img.getexif()
                raw_dt = exif.get(36867) or exif.get(306)
                if isinstance(raw_dt, str) and len(raw_dt) >= 10:
                    return raw_dt[:10].replace(":", "-")
        except Exception:
            pass
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%d")


def _ensure_webp_thumb(path: Path, rel_path: str) -> Optional[Path]:
    if not HAS_PIL:
        return None
    THUMBS_DIR.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(f"{rel_path}:{path.stat().st_mtime_ns}".encode("utf-8")).hexdigest()[:16]
    thumb_path = THUMBS_DIR / f"{digest}.webp"
    if thumb_path.is_file():
        return thumb_path
    try:
        with Image.open(path) as img:
            img = ImageOps.exif_transpose(img)
            img.thumbnail((640, 640))
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGB")
            img.save(thumb_path, format="WEBP", quality=78, method=4)
        return thumb_path
    except Exception:
        return None


@router.get("")
def list_photos(
    album: str = Query(default="all"),
    month: str = Query(default="all"),
    q: str = Query(default=""),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    PHOTOS_ROOT.mkdir(parents=True, exist_ok=True)
    root = PHOTOS_ROOT.resolve()

    all_items: List[Dict[str, Any]] = []
    albums_set = set()
    months_set = set()

    for p in root.rglob("*"):
        if not p.is_file() or p.name.startswith(".") or p.suffix.lower() not in IMAGE_EXTS:
            continue
        rel = str(p.relative_to(root)).replace("\\", "/")
        parts = p.relative_to(root).parts
        alb = parts[0] if len(parts) > 1 else "默认"
        taken_date = _extract_taken_date(p)
        ym = taken_date[:7]
        albums_set.add(alb)
        months_set.add(ym)
        all_items.append(
            {
                "rel_path": rel,
                "name": p.name,
                "album": alb,
                "taken_date": taken_date,
                "month": ym,
                "size_kb": round(p.stat().st_size / 1024, 1),
            }
        )

    all_items.sort(key=lambda x: (x["taken_date"], x["name"]), reverse=True)
    ql = q.strip().lower()
    filtered = [
        it for it in all_items
        if (album == "all" or it["album"] == album)
        and (month == "all" or it["month"] == month)
        and (not ql or ql in (it["name"] + " " + it["album"] + " " + it["taken_date"]).lower())
    ]
    return {
        "photos_dir": str(root),
        "webp_thumbs": HAS_PIL,
        "albums": sorted(albums_set),
        "months": sorted(months_set, reverse=True),
        "items": filtered,
        "total": len(all_items),
    }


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
        raise HTTPException(status_code=413, detail="单张图片不能超过 30 MB")

    safe_name = Path(filename).name
    ext = Path(safe_name).suffix.lower()
    if ext not in IMAGE_EXTS:
        raise HTTPException(status_code=400, detail=f"不支持的图片格式: {ext or '未知'}")

    safe_album = Path(album.strip() or "默认").name
    dest_dir = PHOTOS_ROOT / safe_album
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / safe_name
    if dest.exists():
        dest = dest_dir / f"{Path(safe_name).stem}_{uuid.uuid4().hex[:6]}{ext}"
    dest.write_bytes(raw)
    rel = str(dest.relative_to(PHOTOS_ROOT)).replace("\\", "/")
    _ensure_webp_thumb(dest, rel)
    return {"ok": True, "rel_path": rel}


@router.get("/thumb")
def get_photo_thumb(
    path: str = Query(...),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    target = _safe_resolve(path)
    thumb = _ensure_webp_thumb(target, path)
    if thumb and thumb.is_file():
        return FileResponse(str(thumb), media_type="image/webp")
    return FileResponse(str(target))


@router.get("/file")
def get_photo_file(
    path: str = Query(...),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    target = _safe_resolve(path)
    return FileResponse(str(target), filename=target.name)


@router.delete("/file")
def delete_photo(
    path: str = Query(...),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    target = _safe_resolve(path)
    target.unlink(missing_ok=True)
    return {"ok": True}


def render_page(service: Service, identity: CurrentIdentity) -> str:
    html = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    return html.replace("__SERVICE_NAME__", service.name)
