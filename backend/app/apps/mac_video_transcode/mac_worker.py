#!/usr/bin/env python3
"""Mac Async Media & Photo Indexing Worker (FFmpeg VideoToolbox + Photo Delta Sync).

Run HTTP worker on MacBook Pro:
    python3 mac_worker.py serve --port 8765 --pi-url http://pi5.local:8000

Run one-off photo delta sync CLI:
    python3 mac_worker.py sync-photos --dir ~/Pictures/PortalLibrary --pi-url http://pi5.local:8000
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import shlex
import shutil
import subprocess
import threading
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, Optional

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".dng"}
VIDEO_EXTS = {".mov", ".mp4"}

try:
    from PIL import Image, ImageOps  # type: ignore
    HAS_PIL = True
except Exception:
    HAS_PIL = False


def ensure_exif_date(path: Path) -> str:
    """Backfill DateTimeOriginal / OffsetTimeOriginal via exiftool when missing."""
    mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).astimezone()
    iso_dt = mtime.isoformat(timespec="seconds")
    if not shutil.which("exiftool"):
        return iso_dt
    out = subprocess.run(
        ["exiftool", "-s3", "-DateTimeOriginal", "-OffsetTimeOriginal", str(path)],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip().splitlines()
    if out and out[0].strip():
        dt_part = out[0].strip().replace(":", "-", 2)
        off_part = out[1].strip() if len(out) > 1 and out[1].strip() else mtime.strftime("%z")
        if len(off_part) == 5 and ":" not in off_part:
            off_part = f"{off_part[:3]}:{off_part[3:]}"
        return f"{dt_part.replace(' ', 'T')}{off_part}"

    # Backfill missing EXIF header without re-encoding image pixels
    exif_dt = mtime.strftime("%Y:%m:%d %H:%M:%S")
    offset = mtime.strftime("%z")
    offset_colon = f"{offset[:3]}:{offset[3:]}" if len(offset) == 5 else "+00:00"
    subprocess.run(
        [
            "exiftool",
            "-overwrite_original",
            f"-DateTimeOriginal={exif_dt}",
            f"-OffsetTimeOriginal={offset_colon}",
            str(path),
        ],
        capture_output=True,
        check=False,
    )
    return iso_dt


def make_webp_thumb_b64(path: Path, width: int = 360) -> Optional[str]:
    if not HAS_PIL:
        return None
    try:
        with Image.open(path) as img:
            img = ImageOps.exif_transpose(img)
            img.thumbnail((width, width * 2))
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGB")
            buf = io.BytesIO()
            img.save(buf, format="WEBP", quality=76, method=4)
            return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return None


def run_photo_delta_sync(source_dir: Path, pi_url: str, node_name: str = "macbook") -> Dict[str, int]:
    """Scan local photos, pair Live Photos, generate color WebP thumbs, and delta-push to Pi 5."""
    root = source_dir.expanduser().resolve()
    if not root.exists():
        return {"indexed": 0, "pending": 0}

    files = [p for p in sorted(root.rglob("*")) if p.is_file() and not p.name.startswith(".")]
    videos_by_stem = {
        (p.parent, p.stem.lower()): p
        for p in files
        if p.suffix.lower() in VIDEO_EXTS
    }
    images = [p for p in files if p.suffix.lower() in IMAGE_EXTS]

    indexed = 0
    pending = len(images)
    for img in images:
        rel = str(img.relative_to(root)).replace("\\", "/")
        photo_id = hashlib.sha1(rel.encode("utf-8")).hexdigest()[:16]
        taken_at = ensure_exif_date(img)
        live_vid = videos_by_stem.get((img.parent, img.stem.lower()))
        thumb_b64 = make_webp_thumb_b64(img)
        payload = {
            "photo_id": photo_id,
            "orig_path": str(img),
            "rel_path": rel,
            "filename": img.name,
            "album": img.parent.name if img.parent != root else "默认",
            "storage_node": node_name,
            "taken_at": taken_at,
            "live_video_path": str(live_vid) if live_vid else "",
            "size_bytes": img.stat().st_size,
            "thumb_webp_b64": thumb_b64 or "",
        }
        try:
            req = urllib.request.Request(
                f"{pi_url.rstrip('/')}/api/photos/delta-sync",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=15).close()
            indexed += 1
            pending -= 1
        except Exception:
            continue

    try:
        rep = urllib.request.Request(
            f"{pi_url.rstrip('/')}/api/transcode/photo-sync/report",
            data=json.dumps({"indexed_count": indexed, "pending_count": pending, "last_sync_status": "done"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(rep, timeout=5).close()
    except Exception:
        pass
    return {"indexed": indexed, "pending": pending}


class WorkerHandler(BaseHTTPRequestHandler):
    pi_url: str = "http://pi5.local:8000"

    def _send_json(self, code: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json(200, {
                "ok": True,
                "ffmpeg": bool(shutil.which("ffmpeg")),
                "exiftool": bool(shutil.which("exiftool")),
                "pillow": HAS_PIL,
            })
            return
        self._send_json(404, {"detail": "Not Found"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        if self.path == "/jobs":
            cmd = body.get("command", "")
            if not cmd.startswith("ffmpeg "):
                self._send_json(400, {"detail": "Invalid command"})
                return
            threading.Thread(target=lambda: subprocess.run(shlex.split(cmd), check=False), daemon=True).start()
            self._send_json(202, {"accepted": True, "job_id": body.get("id")})
            return
        if self.path == "/photo-sync":
            src = Path(body.get("source_dir") or "~/Pictures/PortalLibrary")
            threading.Thread(target=run_photo_delta_sync, args=(src, self.pi_url), daemon=True).start()
            self._send_json(202, {"accepted": True})
            return
        self._send_json(404, {"detail": "Not Found"})


def main() -> None:
    parser = argparse.ArgumentParser(description="Mac Async Media & Photo Indexing Worker")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_srv = sub.add_parser("serve", help="Run HTTP worker daemon")
    p_srv.add_argument("--host", default="0.0.0.0")
    p_srv.add_argument("--port", type=int, default=8765)
    p_srv.add_argument("--pi-url", default="http://pi5.local:8000")

    p_sync = sub.add_parser("sync-photos", help="Run one-off photo delta sync to Pi 5")
    p_sync.add_argument("--dir", required=True, help="Local photo library directory")
    p_sync.add_argument("--pi-url", default="http://pi5.local:8000")
    p_sync.add_argument("--node", default="macbook")

    args = parser.parse_args()
    if args.cmd == "sync-photos":
        res = run_photo_delta_sync(Path(args.dir), args.pi_url, args.node)
        print(f"Delta sync complete: {res}")
        return

    WorkerHandler.pi_url = args.pi_url
    srv = ThreadingHTTPServer((args.host, args.port), WorkerHandler)
    print(f"Mac Media & Indexing Worker listening on http://{args.host}:{args.port}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
