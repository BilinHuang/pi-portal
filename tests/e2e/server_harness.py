"""Isolated loopback-only Portal server harness for Playwright E2E tests.

This module can be imported by tests (using ``IsolatedPortalServer``) and is
also executed directly as a subprocess entry point so that configuration,
database, files, schedulers, and outbound network calls are fully isolated
before ``backend.app.main`` is imported.
"""
from __future__ import annotations

import ipaddress
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlunsplit

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
LOOPBACK_HOST = "127.0.0.1"

SYNTHETIC_PASSWORD = "SynthPass!2026"
SYNTHETIC_USERS: Tuple[Tuple[str, str, str], ...] = (
    ("e2e_mobile", SYNTHETIC_PASSWORD, "E2E-UNLOCK-MOBILE"),
    ("e2e_tablet", SYNTHETIC_PASSWORD, "E2E-UNLOCK-TABLET"),
    ("e2e_laptop", SYNTHETIC_PASSWORD, "E2E-UNLOCK-LAPTOP"),
    ("e2e_desktop", SYNTHETIC_PASSWORD, "E2E-UNLOCK-DESKTOP"),
)
SYNTHETIC_CHAPTER_TITLE = "001_合成测试首章"
SYNTHETIC_CHAPTER_CONTENT = (
    "这是用于浏览器端到端验收的纯合成章节正文。\n"
    "用于验证受限应用解锁、刷新续读与退出后 404 门禁。"
)
SYNTHETIC_NOTE_TITLE = "合成验收公告"
SYNTHETIC_NOTE_CONTENT = "仅用于隔离浏览器测试的合成便签内容。"

SENSITIVE_ENV_KEYS = (
    "NOTIFY_API_KEY",
    "NOTIFY_CHANNELS_INFO",
    "NOTIFY_CHANNELS_WARNING",
    "NOTIFY_CHANNELS_CRITICAL",
    "WXPUSHER_APP_TOKEN",
    "WXPUSHER_UID",
    "WECOM_API_BASE_URL",
    "WECOM_CORP_ID",
    "WECOM_CORP_SECRET",
    "WECOM_AGENT_ID",
    "WECOM_TO_USER",
    "BARK_BASE_URL",
    "BARK_DEVICE_KEY",
    "BARK_SOUND",
    "WIN_WX_RELAY_URL",
    "WIN_WX_RELAY_TOKEN",
    "WIN_BOT_URL",
    "BOT_API_TOKEN",
    "PORTAL_PHOTO_SYNC_TOKEN",
    "PORTAL_PHOTO_NODE_ROOTS",
    "MAC_WORKER_TOKEN",
    "MAC_AI_ALLOWED_HOSTS",
    "PORTAL_REG_ANSWERS_JSON",
)


def build_loopback_url(port: int, path: str = "") -> str:
    """Build a loopback HTTP URL for the ephemeral test server."""
    return urlunsplit(("http", f"{LOOPBACK_HOST}:{port}", path, "", ""))


def is_loopback_host(host: Optional[str]) -> bool:
    """Return True only for loopback hostnames or IP addresses."""
    if not host:
        return True
    cleaned = host.strip().lower().strip("[]")
    if cleaned in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def install_outbound_network_guard() -> None:
    """Block all non-loopback outbound socket connections inside the server process."""
    orig_connect = socket.socket.connect
    orig_connect_ex = socket.socket.connect_ex
    orig_create_connection = socket.create_connection

    def _assert_allowed(sock: socket.socket, address) -> None:
        if sock.family == getattr(socket, "AF_UNIX", -1):
            return
        if isinstance(address, tuple) and address:
            host = str(address[0])
            if not is_loopback_host(host):
                raise PermissionError(
                    f"Blocked non-loopback outbound connection to {address!r} in isolated E2E server"
                )

    def _guarded_connect(self: socket.socket, address):
        _assert_allowed(self, address)
        return orig_connect(self, address)

    def _guarded_connect_ex(self: socket.socket, address):
        _assert_allowed(self, address)
        return orig_connect_ex(self, address)

    def _guarded_create_connection(address, *args, **kwargs):
        if isinstance(address, tuple) and address:
            host = str(address[0])
            if not is_loopback_host(host):
                raise PermissionError(
                    f"Blocked non-loopback create_connection to {address!r} in isolated E2E server"
                )
        return orig_create_connection(address, *args, **kwargs)

    socket.socket.connect = _guarded_connect  # type: ignore[method-assign]
    socket.socket.connect_ex = _guarded_connect_ex  # type: ignore[method-assign]
    socket.create_connection = _guarded_create_connection  # type: ignore[assignment]


def _seed_synthetic_data(session_factory, novels_dir: Path) -> None:
    """Populate isolated SQLite DB and temporary novels folder with synthetic data only."""
    from backend.app.models import ActivationCode, Note, Service, User
    from backend.app.security import hash_password

    chapter_dir = novels_dir / "epoch1" / "合成测试篇"
    chapter_dir.mkdir(parents=True, exist_ok=True)
    (chapter_dir / f"{SYNTHETIC_CHAPTER_TITLE}.txt").write_text(
        SYNTHETIC_CHAPTER_CONTENT,
        encoding="utf-8",
    )

    with session_factory() as db:
        for username, password, code in SYNTHETIC_USERS:
            db.add(
                User(
                    username=username,
                    password_hash=hash_password(password),
                    role="user",
                    user_tag="测试",
                    ai_daily_limit=10,
                    ai_used_today=0,
                    ai_rpm_limit=5,
                )
            )
            db.add(
                ActivationCode(
                    code=code,
                    description=f"Synthetic E2E unlock code for {username}",
                    grant_tier="18+",
                    grant_service_slug=None,
                    max_uses=2,
                    used_count=0,
                    is_active=True,
                )
            )

        db.add_all(
            [
                Service(
                    slug="pi-status-note",
                    name="公告与便签",
                    description="合成公开便签服务，用于验证内联脚本与交互。",
                    icon="📋",
                    tier="6+",
                    target_url="/apps/pi-status-note",
                    open_in_new_tab=False,
                    sort_order=1,
                    status="active",
                    is_enabled=True,
                ),
                Service(
                    slug="speedtest-node",
                    name="连接测速",
                    description="合成公开测速服务。",
                    icon="🚀",
                    tier="6+",
                    target_url="/apps/speedtest-node",
                    open_in_new_tab=False,
                    sort_order=2,
                    status="active",
                    is_enabled=True,
                ),
                Service(
                    slug="novel-reader",
                    name="本地小说阅读",
                    description="合成受限阅读器，需兑换 18+ 激活码后访问。",
                    icon="📖",
                    tier="18+",
                    target_url="/apps/novel-reader",
                    open_in_new_tab=False,
                    sort_order=1,
                    status="active",
                    is_enabled=True,
                ),
            ]
        )

        db.add(
            Note(
                title=SYNTHETIC_NOTE_TITLE,
                content=SYNTHETIC_NOTE_CONTENT,
                category="memo",
                priority="info",
                is_pinned=True,
                author="e2e_mobile",
            )
        )
        db.commit()


def _run_isolated_server_process(runtime_dir: Path, ready_file: Path) -> None:
    """Entry point executed in a clean subprocess to boot an isolated Portal instance."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))

    # 1. Block non-loopback outbound network traffic before importing backend code.
    install_outbound_network_guard()

    # 2. Prevent python-dotenv from ever reading a real backend/.env file.
    import dotenv

    dotenv.load_dotenv = lambda *args, **kwargs: False  # type: ignore[assignment]

    # 3. Prepare isolated temp directories (never touching real data/, keys/, novels/, frontend/).
    temp_data = runtime_dir / "data"
    temp_keys = runtime_dir / "keys"
    temp_novels = runtime_dir / "novels"
    temp_frontend = runtime_dir / "frontend"
    temp_data.mkdir(parents=True, exist_ok=True)
    temp_keys.mkdir(parents=True, exist_ok=True)
    temp_novels.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        REPO_ROOT / "frontend",
        temp_frontend,
        ignore=shutil.ignore_patterns("fonts"),
    )

    # 4. Import config first with synthetic env vars, then redirect all paths before database/main import.
    import backend.app.config as portal_config

    portal_config.DATA_DIR = temp_data
    portal_config.DB_PATH = temp_data / "dashboard.db"
    portal_config.STUDIO_OUTPUT_DIR = temp_data / "studio_outputs"
    portal_config.STUDIO_INPUT_DIR = temp_data / "studio_inputs"
    portal_config.KEYS_DIR = temp_keys
    portal_config.NOVELS_DIR = temp_novels
    portal_config.FRONTEND_DIR = temp_frontend

    # 5. Disable background schedulers before importing backend.app.main.
    from backend.app.services import scheduler as portal_scheduler_mod
    from backend.app.services import task_scheduler as task_scheduler_mod

    portal_scheduler_mod.portal_scheduler.register = lambda *args, **kwargs: None  # type: ignore[method-assign]
    portal_scheduler_mod.portal_scheduler.start = lambda *args, **kwargs: None  # type: ignore[method-assign]

    async def _noop_stop(*_args, **_kwargs) -> None:
        return None

    portal_scheduler_mod.portal_scheduler.stop = _noop_stop  # type: ignore[method-assign]
    task_scheduler_mod.task_scheduler.start = lambda *args, **kwargs: 0  # type: ignore[method-assign]
    task_scheduler_mod.task_scheduler.shutdown = lambda *args, **kwargs: None  # type: ignore[method-assign]
    task_scheduler_mod.task_scheduler.restore_tasks = lambda *args, **kwargs: 0  # type: ignore[method-assign]

    # 6. Now safely import database & main (creates tables inside temp_data/dashboard.db only).
    from backend.app import database as portal_database
    from backend.app.main import app as portal_app

    _seed_synthetic_data(portal_database.SessionLocal, temp_novels)

    # 7. Bind an ephemeral loopback-only socket so there is no port race.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((LOOPBACK_HOST, 0))
    port = int(sock.getsockname()[1])
    sock.listen(128)

    ready_payload = {
        "host": LOOPBACK_HOST,
        "port": port,
        "base_url": build_loopback_url(port),
        "db_path": str(portal_config.DB_PATH),
    }
    ready_file.write_text(json.dumps(ready_payload), encoding="utf-8")

    import uvicorn

    config = uvicorn.Config(
        portal_app,
        host=LOOPBACK_HOST,
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config=config)
    try:
        server.run(sockets=[sock])
    finally:
        sock.close()


@dataclass
class IsolatedPortalInfo:
    base_url: str
    port: int
    runtime_dir: Path
    db_path: Path


class IsolatedPortalServer:
    """Lifecycle manager that starts and stops an isolated loopback Portal subprocess."""

    def __init__(self, startup_timeout_sec: float = 20.0) -> None:
        self._startup_timeout_sec = startup_timeout_sec
        self._temp_dir: Optional[tempfile.TemporaryDirectory[str]] = None
        self._proc: Optional[subprocess.Popen[str]] = None
        self.info: Optional[IsolatedPortalInfo] = None

    def start(self) -> IsolatedPortalInfo:
        self._temp_dir = tempfile.TemporaryDirectory(prefix="portal-e2e-server-")
        runtime_dir = Path(self._temp_dir.name)
        ready_file = runtime_dir / "ready.json"

        env = dict(os.environ)
        for key in SENSITIVE_ENV_KEYS:
            env.pop(key, None)
        env["DASHBOARD_SECRET_KEY"] = "e2e-synthetic-secret-key-0123456789abcdef0123456789abcdef"
        env["PORTAL_COOKIE_SECURE"] = "0"
        env["PORTAL_KEYS_DIR"] = str(runtime_dir / "keys")
        env["PORTAL_NOVELS_DIR"] = str(runtime_dir / "novels")
        env["PYTHONUNBUFFERED"] = "1"

        self._proc = subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "--runtime-dir",
                str(runtime_dir),
                "--ready-file",
                str(ready_file),
            ],
            cwd=str(REPO_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        deadline = time.monotonic() + self._startup_timeout_sec
        ready_data: Optional[Dict[str, object]] = None
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                out, err = self._proc.communicate(timeout=5)
                raise RuntimeError(
                    f"Isolated Portal server exited early (code={self._proc.returncode}):\n"
                    f"STDOUT:\n{out}\nSTDERR:\n{err}"
                )
            if ready_file.exists():
                try:
                    ready_data = json.loads(ready_file.read_text(encoding="utf-8"))
                    break
                except json.JSONDecodeError:
                    pass
            time.sleep(0.05)

        if not ready_data:
            self.stop()
            raise TimeoutError("Timed out waiting for isolated Portal server ready file")

        base_url = str(ready_data["base_url"])
        port = int(ready_data["port"])  # type: ignore[arg-type]
        db_path = Path(str(ready_data["db_path"]))

        # Wait until /api/auth/me answers HTTP 200 over loopback.
        with httpx.Client(timeout=2.0) as client:
            while time.monotonic() < deadline:
                if self._proc.poll() is not None:
                    out, err = self._proc.communicate(timeout=5)
                    raise RuntimeError(
                        f"Isolated Portal server crashed during boot:\nSTDOUT:\n{out}\nSTDERR:\n{err}"
                    )
                try:
                    resp = client.get(f"{base_url}/api/auth/me")
                    if resp.status_code == 200:
                        self.info = IsolatedPortalInfo(
                            base_url=base_url,
                            port=port,
                            runtime_dir=runtime_dir,
                            db_path=db_path,
                        )
                        return self.info
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)

        self.stop()
        raise TimeoutError(f"Timed out waiting for isolated Portal HTTP readiness at {base_url}")

    def stop(self) -> None:
        if self._proc is not None:
            if self._proc.poll() is None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=5)
            if self._proc.stdout:
                self._proc.stdout.close()
            if self._proc.stderr:
                self._proc.stderr.close()
            self._proc = None

        if self._temp_dir is not None:
            self._temp_dir.cleanup()
            self._temp_dir = None
        self.info = None


def _main(argv: List[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Run isolated loopback Pi Portal for E2E tests")
    parser.add_argument("--runtime-dir", required=True, type=Path)
    parser.add_argument("--ready-file", required=True, type=Path)
    args = parser.parse_args(argv)
    _run_isolated_server_process(args.runtime_dir, args.ready_file)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
