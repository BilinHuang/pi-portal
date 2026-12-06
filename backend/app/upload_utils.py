"""Streaming file upload helpers with strict size caps and temp-file cleanup."""
from __future__ import annotations

import os
import uuid
from pathlib import Path

from fastapi import HTTPException, Request

DEFAULT_CHUNK_SIZE = 1024 * 1024  # 1 MiB


async def stream_request_to_file(
    request: Request,
    dest_path: Path,
    max_bytes: int,
    empty_detail: str = "文件内容为空",
    too_large_detail: str = "文件体积超出限制",
) -> int:
    """Stream an HTTP request body to disk via a temp file while enforcing max_bytes."""
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            declared = int(content_length)
            if declared > max_bytes:
                raise HTTPException(status_code=413, detail=too_large_detail)
        except ValueError:
            pass

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.parent / f".upload_{uuid.uuid4().hex}.tmp"
    written = 0
    try:
        with tmp_path.open("wb") as fh:
            async for chunk in request.stream():
                if not chunk:
                    continue
                written += len(chunk)
                if written > max_bytes:
                    raise HTTPException(status_code=413, detail=too_large_detail)
                fh.write(chunk)

        if written == 0:
            raise HTTPException(status_code=400, detail=empty_detail)

        os.replace(tmp_path, dest_path)
        return written
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
