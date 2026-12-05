"""Private Photos API router and page renderer."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from ...config import DATA_DIR
from ...database import get_db
from ...dependencies import CurrentIdentity, can_launch_service, get_current_identity
from ...models import Service

router = APIRouter(prefix="/api/photos", tags=["immich-photos"])

APP_DATA_DIR = DATA_DIR / "immich_photos"
UPLOADS_DIR = APP_DATA_DIR / "uploads"
INDEX_FILE = APP_DATA_DIR / "index.json"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif"}
MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB


def _require_access(identity: CurrentIdentity, db: Session) -> None:
    svc = db.query(Service).filter(Service.slug == "immich-photos").first()
    if svc and not can_launch_service(identity, svc):
        raise HTTPException(status_code=404, detail="Not Found")


def _load_index() -> List[Dict[str, Any]]:
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    if INDEX_FILE.exists():
        try:
            return json.loads(INDEX_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return []


def _save_index(items: List[Dict[str, Any]]) -> None:
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    INDEX_FILE.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


@router.get("")
def list_photos(
    album: str = Query(default="all"),
    q: str = Query(default=""),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    items = _load_index()
    albums = sorted({it.get("album", "默认") for it in items})
    ql = q.strip().lower()
    filtered = []
    for it in items:
        if album != "all" and it.get("album", "默认") != album:
            continue
        if ql and ql not in (it.get("caption", "") + it.get("orig_name", "") + it.get("album", "")).lower():
            continue
        filtered.append(it)
    return {"albums": albums, "items": filtered, "total": len(items)}


@router.post("/upload")
async def upload_photo(
    request: Request,
    filename: str = Query(..., min_length=1),
    album: str = Query(default="默认"),
    caption: str = Query(default=""),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    raw = await request.body()
    if not raw:
        raise HTTPException(status_code=400, detail="文件内容为空")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="单张图片不能超过 25 MB")

    safe_orig = Path(filename).name
    ext = Path(safe_orig).suffix.lower()
    if ext not in IMAGE_EXTS:
        raise HTTPException(status_code=400, detail=f"不支持的图片格式: {ext or '未知'}")

    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    pid = uuid.uuid4().hex[:12]
    stored_name = f"{pid}{ext}"
    (UPLOADS_DIR / stored_name).write_bytes(raw)

    record = {
        "id": pid,
        "stored_name": stored_name,
        "orig_name": safe_orig,
        "album": album.strip() or "默认",
        "caption": caption.strip(),
        "size_kb": round(len(raw) / 1024, 1),
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
    }
    items = _load_index()
    items.insert(0, record)
    _save_index(items)
    return record


@router.get("/file/{stored_name}")
def get_photo_file(
    stored_name: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    safe = Path(stored_name).name
    target = (UPLOADS_DIR / safe).resolve()
    if not str(target).startswith(str(UPLOADS_DIR.resolve())) or not target.is_file():
        raise HTTPException(status_code=404, detail="Not Found")
    return FileResponse(str(target))


@router.delete("/{photo_id}")
def delete_photo(
    photo_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    items = _load_index()
    kept = []
    for it in items:
        if it["id"] == photo_id:
            fpath = UPLOADS_DIR / Path(it["stored_name"]).name
            if fpath.is_file():
                fpath.unlink(missing_ok=True)
        else:
            kept.append(it)
    _save_index(kept)
    return {"ok": True}


def render_page(service: Service, identity: CurrentIdentity) -> str:
    html = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    return html.replace("__SERVICE_NAME__", service.name)
