#!/usr/bin/env python3
"""Mac Async Media & Photo Indexing Worker (FFmpeg VideoToolbox + Photo Delta Sync).

Run authenticated HTTP worker on MacBook Pro (binds 127.0.0.1 by default):
    MAC_WORKER_TOKEN=your-secret python3 mac_worker.py serve \
        --host 127.0.0.1 --port 8765 --pi-url http://pi5.local:8000 \
        --input-dir ~/Movies/PortalTranscode/in \
        --output-dir ~/Movies/PortalTranscode/out \
        --photo-dir ~/Pictures/PortalLibrary

Run one-off photo delta sync CLI:
    PORTAL_PHOTO_SYNC_TOKEN=your-sync-secret python3 mac_worker.py sync-photos \
        --dir ~/Pictures/PortalLibrary --pi-url http://pi5.local:8000
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import http.client
import io
import json
import os
import re
import shutil
import subprocess
import threading
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Optional

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".dng"}
VIDEO_EXTS = {".mov", ".mp4"}
SAFE_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")

# Fixed, whitelisted FFmpeg presets — Worker never executes caller-supplied FFmpeg args.
FFMPEG_PRESETS: Dict[str, Dict[str, object]] = {
    "mov_hevc_vt": {
        "ext": ".mp4",
        "args": ["-c:v", "hevc_videotoolbox", "-q:v", "62", "-tag:v", "hvc1", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart"],
    },
    "h264_1080p_vt": {
        "ext": ".mp4",
        "args": ["-vf", "scale=-2:1080", "-c:v", "h264_videotoolbox", "-b:v", "5M", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart"],
    },
    "scale_720p_vt": {
        "ext": ".mp4",
        "args": ["-vf", "scale=-2:720", "-c:v", "hevc_videotoolbox", "-q:v", "58", "-tag:v", "hvc1", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart"],
    },
    "audio_aac": {
        "ext": ".m4a",
        "args": ["-vn", "-c:a", "aac", "-b:a", "192k"],
    },
}

try:
    from PIL import Image, ImageOps  # type: ignore
    HAS_PIL = True
except Exception:
    HAS_PIL = False


def resolve_within_root(target: Path, allowed_root: Path, allow_root: bool = False) -> Path:
    root = allowed_root.expanduser().resolve()
    resolved = target.expanduser().resolve(strict=False)
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"Path outside allowed root: {resolved}") from exc
    if not allow_root and resolved == root:
        raise ValueError("Path cannot be root directory itself")
    return resolved


def build_preset_argv(input_path: Path, output_path: Path, preset_id: str) -> List[str]:
    preset = FFMPEG_PRESETS.get(preset_id)
    if not preset:
        raise ValueError(f"Unsupported preset: {preset_id}")
    args = list(preset["args"])  # type: ignore[arg-type]
    return ["ffmpeg", "-y", "-i", str(input_path), *args, str(output_path)]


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


def _auth_headers(token: str, header_name: str = "X-Worker-Token") -> Dict[str, str]:
    headers: Dict[str, str] = {}
    if token:
        headers[header_name] = token
    return headers


def run_photo_delta_sync(
    source_dir: Path,
    pi_url: str,
    node_name: str = "macbook",
    photo_sync_token: str = "",
    worker_token: str = "",
) -> Dict[str, int]:
    """Scan local photos, pair Live Photos, generate color WebP thumbs, and delta-push to Pi 5."""
    root = source_dir.expanduser().resolve()
    if not root.exists() or not root.is_dir():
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
            headers = {"Content-Type": "application/json", **_auth_headers(photo_sync_token, "X-Sync-Token")}
            req = urllib.request.Request(
                f"{pi_url.rstrip('/')}/api/photos/delta-sync",
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            urllib.request.urlopen(req, timeout=15).close()
            indexed += 1
            pending -= 1
        except Exception:
            continue

    try:
        headers = {"Content-Type": "application/json", **_auth_headers(worker_token, "X-Worker-Token")}
        rep = urllib.request.Request(
            f"{pi_url.rstrip('/')}/api/transcode/photo-sync/report",
            data=json.dumps({"indexed_count": indexed, "pending_count": pending, "last_sync_status": "done"}).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        urllib.request.urlopen(rep, timeout=5).close()
    except Exception:
        pass
    return {"indexed": indexed, "pending": pending}


def _report_job_result(
    pi_url: str,
    worker_token: str,
    job_id: str,
    status: str,
    output_path: str = "",
    error: str = "",
) -> None:
    payload = {"status": status, "output_path": output_path, "error": error[:400]}
    headers = {"Content-Type": "application/json", **_auth_headers(worker_token, "X-Worker-Token")}
    req = urllib.request.Request(
        f"{pi_url.rstrip('/')}/api/transcode/worker/jobs/{job_id}/report",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        urllib.request.urlopen(req, timeout=10).close()
    except Exception:
        pass


def _download_file_from_pi(url: str, worker_token: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers=_auth_headers(worker_token, "X-Worker-Token"), method="GET")
    with urllib.request.urlopen(req, timeout=300) as resp, dest.open("wb") as fh:
        shutil.copyfileobj(resp, fh, length=1024 * 1024)


def _upload_output_to_pi(url: str, worker_token: str, output_file: Path) -> str:
    """Stream-upload a transcoded output file to Pi in 1 MiB chunks without loading it into RAM."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Invalid upload URL: {url}")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    target_path = parsed.path or "/"
    if parsed.query:
        target_path += f"?{parsed.query}"

    file_size = output_file.stat().st_size
    conn_cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(parsed.hostname, port, timeout=600)
    try:
        conn.putrequest("POST", target_path)
        conn.putheader("Content-Type", "application/octet-stream")
        conn.putheader("Content-Length", str(file_size))
        conn.putheader("X-Output-Filename", urllib.parse.quote(output_file.name, safe=""))
        if worker_token:
            conn.putheader("X-Worker-Token", worker_token)
        conn.endheaders()

        with output_file.open("rb") as fh:
            while True:
                chunk = fh.read(1024 * 1024)
                if not chunk:
                    break
                conn.send(chunk)

        resp = conn.getresponse()
        body = resp.read().decode("utf-8", errors="ignore")
        if resp.status < 200 or resp.status >= 300:
            raise RuntimeError(f"Output upload failed: HTTP {resp.status} {body[:200]}")
        payload = json.loads(body or "{}")
        return str(payload.get("output_path") or output_file)
    finally:
        conn.close()


def execute_transcode_job(
    job: dict,
    pi_url: str,
    worker_token: str,
    input_root: Path,
    output_root: Path,
) -> None:
    job_id = str(job.get("id") or "")
    preset_id = str(job.get("preset") or "")
    downloaded_temp: Optional[Path] = None
    try:
        if preset_id not in FFMPEG_PRESETS:
            raise ValueError(f"Unsupported preset: {preset_id}")

        input_root.mkdir(parents=True, exist_ok=True)
        output_root.mkdir(parents=True, exist_ok=True)

        download_path = str(job.get("download_path") or "").strip()
        if download_path:
            safe_name = Path(str(job.get("filename") or f"{job_id}.mp4")).name
            local_in = resolve_within_root(input_root / f"{job_id}_{safe_name}", input_root)
            _download_file_from_pi(f"{pi_url.rstrip('/')}{download_path}", worker_token, local_in)
            downloaded_temp = local_in
        else:
            raw_src = str(job.get("source_path") or "").strip()
            if not raw_src:
                raise ValueError("Missing source_path")
            candidate = Path(raw_src)
            if not candidate.is_absolute():
                candidate = input_root / candidate
            local_in = resolve_within_root(candidate, input_root)
            if not local_in.is_file():
                raise FileNotFoundError(f"Input file not found inside allowed input root: {local_in.name}")

        ext = str(FFMPEG_PRESETS[preset_id]["ext"])
        out_name = f"{local_in.stem}_{preset_id}_{job_id}{ext}"
        local_out = resolve_within_root(output_root / out_name, output_root)

        argv = build_preset_argv(local_in, local_out, preset_id)
        proc = subprocess.run(argv, capture_output=True, text=True, check=False)
        if proc.returncode != 0 or not local_out.is_file():
            err_tail = (proc.stderr or proc.stdout or f"ffmpeg exited {proc.returncode}").strip()[-300:]
            _report_job_result(pi_url, worker_token, job_id, "failed", error=err_tail)
            return

        reported_output = str(local_out)
        upload_path = str(job.get("upload_output_path") or "").strip()
        if upload_path:
            reported_output = _upload_output_to_pi(
                f"{pi_url.rstrip('/')}{upload_path}",
                worker_token,
                local_out,
            )

        _report_job_result(pi_url, worker_token, job_id, "done", output_path=reported_output)
    except Exception as exc:
        _report_job_result(pi_url, worker_token, job_id, "failed", error=str(exc))
    finally:
        if downloaded_temp:
            downloaded_temp.unlink(missing_ok=True)


class WorkerHandler(BaseHTTPRequestHandler):
    pi_url: str = "http://pi5.local:8000"
    worker_token: str = ""
    photo_sync_token: str = ""
    input_root: Path = Path("~/Movies/PortalTranscode/in").expanduser().resolve()
    output_root: Path = Path("~/Movies/PortalTranscode/out").expanduser().resolve()
    photo_root: Path = Path("~/Pictures/PortalLibrary").expanduser().resolve()

    def _send_json(self, code: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _is_authorized(self) -> bool:
        expected = self.worker_token.strip()
        if not expected:
            return False
        provided = (self.headers.get("X-Worker-Token") or "").strip()
        if not provided:
            auth = (self.headers.get("Authorization") or "").strip()
            if auth.lower().startswith("bearer "):
                provided = auth[7:].strip()
        return bool(provided) and hmac.compare_digest(provided, expected)

    def do_GET(self) -> None:
        if not self._is_authorized():
            self._send_json(401, {"detail": "Unauthorized"})
            return
        if self.path == "/health":
            self._send_json(200, {
                "ok": True,
                "ffmpeg": bool(shutil.which("ffmpeg")),
                "exiftool": bool(shutil.which("exiftool")),
                "pillow": HAS_PIL,
                "presets": sorted(FFMPEG_PRESETS.keys()),
            })
            return
        self._send_json(404, {"detail": "Not Found"})

    def do_POST(self) -> None:
        if not self._is_authorized():
            self._send_json(401, {"detail": "Unauthorized"})
            return

        length = int(self.headers.get("Content-Length", "0"))
        if length > 1024 * 1024:
            self._send_json(413, {"detail": "Payload too large"})
            return
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except Exception:
            self._send_json(400, {"detail": "Invalid JSON"})
            return

        if self.path == "/jobs":
            job_id = str(body.get("id") or "")
            preset_id = str(body.get("preset") or "")
            if not SAFE_JOB_ID_RE.match(job_id):
                self._send_json(400, {"detail": "Invalid job id"})
                return
            if preset_id not in FFMPEG_PRESETS:
                self._send_json(400, {"detail": "Unsupported preset"})
                return
            # Validate local path synchronously if no HTTP download_path is provided
            if not body.get("download_path"):
                raw_src = str(body.get("source_path") or "").strip()
                if not raw_src:
                    self._send_json(400, {"detail": "Missing source_path or download_path"})
                    return
                candidate = Path(raw_src)
                if not candidate.is_absolute():
                    candidate = self.input_root / candidate
                try:
                    resolve_within_root(candidate, self.input_root)
                except ValueError:
                    self._send_json(403, {"detail": "Input path outside allowed input directory"})
                    return

            threading.Thread(
                target=execute_transcode_job,
                args=(body, self.pi_url, self.worker_token, self.input_root, self.output_root),
                daemon=True,
            ).start()
            self._send_json(202, {"accepted": True, "job_id": job_id})
            return

        if self.path == "/photo-sync":
            req_dir = str(body.get("source_dir") or "").strip()
            if req_dir:
                candidate = Path(req_dir)
                if not candidate.is_absolute():
                    candidate = self.photo_root / candidate
                try:
                    target_dir = resolve_within_root(candidate, self.photo_root, allow_root=True)
                except ValueError:
                    self._send_json(403, {"detail": "Photo scan directory outside allowed photo root"})
                    return
            else:
                target_dir = self.photo_root

            threading.Thread(
                target=run_photo_delta_sync,
                args=(target_dir, self.pi_url, "macbook", self.photo_sync_token, self.worker_token),
                daemon=True,
            ).start()
            self._send_json(202, {"accepted": True, "source_dir": str(target_dir)})
            return

        self._send_json(404, {"detail": "Not Found"})


def main() -> None:
    parser = argparse.ArgumentParser(description="Mac Async Media & Photo Indexing Worker")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_srv = sub.add_parser("serve", help="Run authenticated HTTP worker daemon")
    p_srv.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    p_srv.add_argument("--port", type=int, default=8765)
    p_srv.add_argument("--pi-url", default="http://pi5.local:8000")
    p_srv.add_argument("--token", default=os.getenv("MAC_WORKER_TOKEN", ""), help="Shared worker auth token")
    p_srv.add_argument("--photo-sync-token", default=os.getenv("PORTAL_PHOTO_SYNC_TOKEN", ""))
    p_srv.add_argument("--input-dir", default="~/Movies/PortalTranscode/in")
    p_srv.add_argument("--output-dir", default="~/Movies/PortalTranscode/out")
    p_srv.add_argument("--photo-dir", default="~/Pictures/PortalLibrary")

    p_sync = sub.add_parser("sync-photos", help="Run one-off photo delta sync to Pi 5")
    p_sync.add_argument("--dir", required=True, help="Local photo library directory")
    p_sync.add_argument("--pi-url", default="http://pi5.local:8000")
    p_sync.add_argument("--node", default="macbook")
    p_sync.add_argument("--photo-sync-token", default=os.getenv("PORTAL_PHOTO_SYNC_TOKEN", ""))
    p_sync.add_argument("--worker-token", default=os.getenv("MAC_WORKER_TOKEN", ""))

    args = parser.parse_args()
    if args.cmd == "sync-photos":
        res = run_photo_delta_sync(
            Path(args.dir),
            args.pi_url,
            args.node,
            photo_sync_token=args.photo_sync_token,
            worker_token=args.worker_token,
        )
        print(f"Delta sync complete: {res}")
        return

    if not args.token.strip():
        raise SystemExit("Refusing to start worker without --token or MAC_WORKER_TOKEN.")

    WorkerHandler.pi_url = args.pi_url
    WorkerHandler.worker_token = args.token.strip()
    WorkerHandler.photo_sync_token = args.photo_sync_token.strip()
    WorkerHandler.input_root = Path(args.input_dir).expanduser().resolve()
    WorkerHandler.output_root = Path(args.output_dir).expanduser().resolve()
    WorkerHandler.photo_root = Path(args.photo_dir).expanduser().resolve()
    WorkerHandler.input_root.mkdir(parents=True, exist_ok=True)
    WorkerHandler.output_root.mkdir(parents=True, exist_ok=True)

    srv = ThreadingHTTPServer((args.host, args.port), WorkerHandler)
    print(f"Mac Media & Indexing Worker listening on http://{args.host}:{args.port}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
