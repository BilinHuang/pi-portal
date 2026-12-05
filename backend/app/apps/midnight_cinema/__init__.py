"""Midnight Cinema (18+) — NVMe HTTP Range direct-play video player with VTT/SRT subtitles & SQLite progress."""
from .router import render_page, router

__all__ = ["router", "render_page"]
