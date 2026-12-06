"""Secret Archive (18+) — directory tree, tag/full-text search, MD/PDF read-only preview & rclone crypt ready."""
from __future__ import annotations

import hashlib
import json
import os
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...config import DATA_DIR
from ...database import get_db
from ...dependencies import CurrentIdentity, ensure_service_access, get_current_identity
from ...models import Service
from ...upload_utils import stream_request_to_file

router = APIRouter(prefix="/api/archive", tags=["secret-archive"])

APP_DATA_DIR = DATA_DIR / "secret_archive"
VAULT_ROOT = Path(os.getenv("PORTAL_ARCHIVE_DIR", str(APP_DATA_DIR / "vault")))
TAGS_FILE = APP_DATA_DIR / "tags.json"
TEXT_EXTS = {".md", ".markdown", ".txt", ".json", ".yaml", ".yml", ".csv", ".log"}
INLINE_SAFE_EXTS = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif"}
MAX_UPLOAD_BYTES = 80 * 1024 * 1024


def _require_access(identity: CurrentIdentity, db: Session) -> None:
    ensure_service_access("secret-archive", identity, db)


def _safe_resolve(rel_path: str, allow_root: bool = False) -> Path:
    VAULT_ROOT.mkdir(parents=True, exist_ok=True)
    root = VAULT_ROOT.resolve()
    cleaned = rel_path.strip().lstrip("/\\")
    target = (root / cleaned).resolve() if cleaned else root
    try:
        target.relative_to(root)
    except ValueError:
        raise HTTPException(status_code=404, detail="Not Found")
    if not allow_root and target == root:
        raise HTTPException(status_code=404, detail="Not Found")
    return target


def _load_tags() -> Dict[str, List[str]]:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    if TAGS_FILE.exists():
        try:
            return json.loads(TAGS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _save_tags(tags: Dict[str, List[str]]) -> None:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    TAGS_FILE.write_text(json.dumps(tags, ensure_ascii=False, indent=2), encoding="utf-8")


def _file_sha256_short(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:12]


class FolderCreate(BaseModel):
    parent: str = ""
    name: str = Field(..., min_length=1, max_length=80)


class TagUpdate(BaseModel):
    rel_path: str
    tags: List[str] = Field(default_factory=list)


@router.get("/browse")
def browse_archive(
    dir: str = Query(default=""),
    q: str = Query(default=""),
    tag: str = Query(default=""),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    root = VAULT_ROOT.resolve()
    VAULT_ROOT.mkdir(parents=True, exist_ok=True)
    tags_map = _load_tags()
    all_tags = sorted({t for tl in tags_map.values() for t in tl})

    ql = q.strip().lower()
    tl = tag.strip()

    if ql or tl:
        matches: List[Dict[str, Any]] = []
        for p in sorted(root.rglob("*")):
            if not p.is_file() or p.name.startswith("."):
                continue
            rel = str(p.relative_to(root)).replace("\\", "/")
            item_tags = tags_map.get(rel, [])
            if tl and tl not in item_tags:
                continue
            matched = not ql or ql in rel.lower() or any(ql in t.lower() for t in item_tags)
            if not matched and p.suffix.lower() in TEXT_EXTS and p.stat().st_size < 1_000_000:
                try:
                    if ql in p.read_text(encoding="utf-8", errors="ignore").lower():
                        matched = True
                except Exception:
                    pass
            if matched:
                matches.append({
                    "kind": "file",
                    "name": p.name,
                    "rel_path": rel,
                    "ext": p.suffix.lower(),
                    "size_kb": round(p.stat().st_size / 1024, 1),
                    "mtime": datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc).isoformat(timespec="seconds"),
                    "tags": item_tags,
                    "previewable": p.suffix.lower() in TEXT_EXTS or p.suffix.lower() == ".pdf",
                })
        return {
            "vault_dir": str(root),
            "current_dir": "",
            "search_mode": True,
            "all_tags": all_tags,
            "entries": matches[:300],
        }

    target_dir = _safe_resolve(dir, allow_root=True)
    if not target_dir.is_dir():
        raise HTTPException(status_code=404, detail="Not Found")

    folders: List[Dict[str, Any]] = []
    files: List[Dict[str, Any]] = []
    for p in sorted(target_dir.iterdir(), key=lambda x: x.name.lower()):
        if p.name.startswith("."):
            continue
        rel = str(p.relative_to(root)).replace("\\", "/")
        if p.is_dir():
            folders.append({"kind": "dir", "name": p.name, "rel_path": rel})
        elif p.is_file():
            files.append({
                "kind": "file",
                "name": p.name,
                "rel_path": rel,
                "ext": p.suffix.lower(),
                "size_kb": round(p.stat().st_size / 1024, 1),
                "mtime": datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc).isoformat(timespec="seconds"),
                "tags": tags_map.get(rel, []),
                "previewable": p.suffix.lower() in TEXT_EXTS or p.suffix.lower() == ".pdf",
            })

    cur_rel = "" if target_dir == root else str(target_dir.relative_to(root)).replace("\\", "/")
    return {
        "vault_dir": str(root),
        "current_dir": cur_rel,
        "search_mode": False,
        "all_tags": all_tags,
        "entries": folders + files,
    }


@router.get("/preview")
def preview_text_file(
    path: str = Query(...),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    target = _safe_resolve(path)
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Not Found")
    ext = target.suffix.lower()
    if ext == ".pdf":
        return {"kind": "pdf", "name": target.name, "sha256": _file_sha256_short(target)}
    if ext in TEXT_EXTS:
        text = target.read_text(encoding="utf-8", errors="replace")[:300_000]
        return {"kind": "markdown" if ext in {".md", ".markdown"} else "text", "name": target.name, "content": text, "sha256": _file_sha256_short(target)}
    return {"kind": "binary", "name": target.name, "sha256": _file_sha256_short(target)}


@router.get("/file")
def serve_archive_file(
    path: str = Query(...),
    download: bool = Query(default=False),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    target = _safe_resolve(path)
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Not Found")
    ext = target.suffix.lower()
    allow_inline = (not download) and (ext in INLINE_SAFE_EXTS)
    encoded_name = urllib.parse.quote(target.name)
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
    }
    if allow_inline:
        headers["Content-Disposition"] = f"inline; filename*=UTF-8''{encoded_name}"
        return FileResponse(str(target), headers=headers)
    headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{encoded_name}"
    return FileResponse(str(target), media_type="application/octet-stream", headers=headers)


@router.post("/folder")
def create_folder(
    body: FolderCreate,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    parent = _safe_resolve(body.parent, allow_root=True)
    safe_name = Path(body.name.strip()).name
    if not safe_name or safe_name in (".", ".."):
        raise HTTPException(status_code=400, detail="目录名无效")
    (parent / safe_name).mkdir(parents=True, exist_ok=True)
    return {"ok": True}


@router.post("/upload")
async def upload_archive_file(
    request: Request,
    dir: str = Query(default=""),
    filename: str = Query(..., min_length=1),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    dest_dir = _safe_resolve(dir, allow_root=True)
    safe_name = Path(filename).name
    if not safe_name or safe_name in (".", ".."):
        raise HTTPException(status_code=400, detail="文件名无效")
    dest = dest_dir / safe_name
    await stream_request_to_file(
        request,
        dest,
        max_bytes=MAX_UPLOAD_BYTES,
        empty_detail="文件为空",
        too_large_detail="单文件不能超过 80 MB",
    )
    return {"ok": True, "name": dest.name}


@router.put("/tags")
def set_item_tags(
    body: TagUpdate,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    _safe_resolve(body.rel_path)
    tags_map = _load_tags()
    clean = [t.strip() for t in body.tags if t.strip()]
    if clean:
        tags_map[body.rel_path] = clean
    else:
        tags_map.pop(body.rel_path, None)
    _save_tags(tags_map)
    return {"ok": True, "tags": clean}


@router.delete("/file")
def delete_archive_file(
    path: str = Query(...),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    target = _safe_resolve(path)
    if target.is_file():
        target.unlink(missing_ok=True)
    return {"ok": True}


def render_page(service: Service, identity: CurrentIdentity) -> str:
    html = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    return html.replace("__SERVICE_NAME__", service.name)
