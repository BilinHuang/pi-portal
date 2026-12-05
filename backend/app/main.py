"""FastAPI Main Application Entrypoint for Pi Stealth Portal."""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import HTTPException as StarletteHTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .apps import (
    family_recipes,
    gitea_git,
    immich_photos,
    mac_ai_assistant,
    mac_video_transcode,
    midnight_cinema,
    music_stream,
    pi_power_console,
    secret_archive,
    smart_home_hub,
    vaultwarden,
    wireguard_panel,
)
from .config import FRONTEND_DIR
from .database import Base, engine, ensure_schema_migrations
from .routers import admin, ai, auth, cwam, notes, notify, reader, relay, services, speedtest, studio, widgets

# Create tables and apply schema migrations automatically on startup
Base.metadata.create_all(bind=engine)
ensure_schema_migrations()

app = FastAPI(
    title="Pi Stealth Portal",
    version="1.5.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

app.include_router(cwam.router)
app.include_router(auth.router)
app.include_router(services.router)
app.include_router(speedtest.router)
app.include_router(notes.router)
app.include_router(notify.router)
app.include_router(widgets.router)
app.include_router(ai.router)
app.include_router(studio.router)
app.include_router(relay.router)
app.include_router(reader.router)
app.include_router(admin.router)
app.include_router(mac_ai_assistant.router)
app.include_router(smart_home_hub.router)
app.include_router(family_recipes.router)
app.include_router(music_stream.router)
app.include_router(immich_photos.router)
app.include_router(mac_video_transcode.router)
app.include_router(gitea_git.router)
app.include_router(vaultwarden.router)
app.include_router(wireguard_panel.router)
app.include_router(midnight_cinema.router)
app.include_router(secret_archive.router)
app.include_router(pi_power_console.router)

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


NOT_FOUND_HTML = """<!DOCTYPE html>
<html lang="zh-CN" data-theme="auto">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>404 Not Found</title>
  <style>
    :root {
      color-scheme: dark;
      --bg-base: #000000;
      --bg-card: #1c1c1e;
      --text-main: #f5f5f7;
      --text-muted: rgba(235, 235, 245, 0.6);
      --accent: #0a84ff;
      --accent-hover: #409cff;
      --shadow-card: none;
    }
    @media (prefers-color-scheme: light) {
      :root {
        color-scheme: light;
        --bg-base: #f5f5f7;
        --bg-card: #ffffff;
        --text-main: #1d1d1f;
        --text-muted: #6e6e73;
        --accent: #0071e3;
        --accent-hover: #0077ed;
        --shadow-card: 0 1px 2px rgba(0, 0, 0, 0.04), 0 6px 20px rgba(0, 0, 0, 0.04);
      }
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      min-height: 100vh;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 1.5rem;
      background: var(--bg-base);
      color: var(--text-main);
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC",
        "Hiragino Sans GB", "Helvetica Neue", "Segoe UI", sans-serif;
      -webkit-font-smoothing: antialiased;
    }
    .box {
      text-align: center;
      padding: 2.5rem 2rem;
      border-radius: 18px;
      background: var(--bg-card);
      box-shadow: var(--shadow-card);
      width: 100%;
      max-width: 400px;
    }
    .code {
      font-size: 3.6rem;
      font-weight: 600;
      letter-spacing: -0.04em;
      font-variant-numeric: tabular-nums;
      line-height: 1.1;
    }
    .msg {
      margin: 0.75rem 0 1.5rem;
      color: var(--text-muted);
      font-size: 0.92rem;
    }
    a {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      padding: 0.5rem 1.25rem;
      border-radius: 999px;
      background: var(--accent);
      color: #ffffff;
      text-decoration: none;
      font-size: 0.88rem;
      font-weight: 500;
      transition: background 0.2s ease;
    }
    a:hover {
      background: var(--accent-hover);
    }
  </style>
</head>
<body>
  <div class="box">
    <h1 class="code">404</h1>
    <p class="msg">The requested URL was not found on this server.</p>
    <a href="/">返回首页</a>
  </div>
</body>
</html>"""


@app.exception_handler(404)
@app.exception_handler(StarletteHTTPException)
async def custom_http_exception_handler(request: Request, exc: StarletteHTTPException):
    """Ensure all 404 errors (real or stealth-masked) look completely identical."""
    if exc.status_code == 404:
        accept = request.headers.get("accept", "")
        if "application/json" in accept or request.url.path.startswith("/api/"):
            return JSONResponse(status_code=404, content={"detail": "Not Found"})
        return HTMLResponse(content=NOT_FOUND_HTML, status_code=404)

    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
    )


@app.get("/", include_in_schema=False)
def serve_dashboard_index():
    """Serve the main Dashboard SPA page."""
    index_file = FRONTEND_DIR / "index.html"
    if not index_file.exists():
        return HTMLResponse("Dashboard frontend not found.", status_code=404)
    return FileResponse(str(index_file))


@app.get("/{full_path:path}", include_in_schema=False)
def catch_all_404(request: Request, full_path: str):
    """Any unmatched route falls through to the exact same 404 handler."""
    accept = request.headers.get("accept", "")
    if "application/json" in accept or full_path.startswith("api/"):
        return JSONResponse(status_code=404, content={"detail": "Not Found"})
    return HTMLResponse(content=NOT_FOUND_HTML, status_code=404)
