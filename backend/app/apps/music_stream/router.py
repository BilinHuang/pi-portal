"""Music Stream API router and page renderer (streams local `mp3/` library)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from ...config import BASE_DIR
from ...database import get_db
from ...dependencies import CurrentIdentity, can_launch_service, get_current_identity
from ...models import Service

router = APIRouter(prefix="/api/music", tags=["music-stream"])

MUSIC_DIR = Path(os.getenv("PORTAL_MUSIC_DIR", str(BASE_DIR / "mp3")))
AUDIO_EXTS = {".mp3", ".flac", ".m4a", ".wav", ".ogg", ".aac"}


def _require_access(identity: CurrentIdentity, db: Session) -> None:
    svc = db.query(Service).filter(Service.slug == "music-stream").first()
    if svc and not can_launch_service(identity, svc):
        raise HTTPException(status_code=404, detail="Not Found")


def _safe_resolve(rel_path: str) -> Path:
    root = MUSIC_DIR.resolve()
    target = (root / rel_path.lstrip("/\\")).resolve()
    if target != root and not str(target).startswith(str(root) + "/"):
        raise HTTPException(status_code=404, detail="Not Found")
    if not target.is_file() or target.suffix.lower() not in AUDIO_EXTS:
        raise HTTPException(status_code=404, detail="Not Found")
    return target


@router.get("/library")
def list_music_library(
    playlist: str = Query(default="all"),
    q: str = Query(default=""),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    root = MUSIC_DIR.resolve()
    if not root.exists():
        return {"music_dir": str(root), "playlists": [], "tracks": []}

    playlists: List[str] = []
    tracks: List[Dict[str, Any]] = []
    query_lower = q.strip().lower()

    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.name.startswith(".") or p.suffix.lower() not in AUDIO_EXTS:
            continue
        rel = p.relative_to(root)
        folder = rel.parts[0] if len(rel.parts) > 1 else "根目录"
        if folder not in playlists:
            playlists.append(folder)
        if playlist != "all" and folder != playlist:
            continue
        if query_lower and query_lower not in p.stem.lower() and query_lower not in folder.lower():
            continue
        tracks.append(
            {
                "title": p.stem,
                "filename": p.name,
                "playlist": folder,
                "rel_path": str(rel).replace("\\", "/"),
                "size_mb": round(p.stat().st_size / (1024 * 1024), 2),
                "ext": p.suffix.lower().lstrip("."),
            }
        )

    return {
        "music_dir": str(root),
        "playlists": playlists,
        "tracks": tracks,
    }


@router.get("/stream")
def stream_track(
    path: str = Query(...),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    target = _safe_resolve(path)
    return FileResponse(str(target), filename=target.name)


def render_page(service: Service, identity: CurrentIdentity) -> str:
    html = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    return html.replace("__SERVICE_NAME__", service.name)
