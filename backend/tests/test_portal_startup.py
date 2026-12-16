"""Isolated empty-database startup, idempotent seed, and FastAPI lifespan API smoke tests."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[2]
REAL_FRONTEND_DIR = REPO_ROOT / "frontend"

# Subprocess helper script: isolates dotenv, config paths, watcher cadence,
# systemd triggers, and outbound HTTP BEFORE importing database/seed_data/main.
_SUBPROCESS_HARNESS = r"""
import asyncio
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess as _subprocess
import sys

repo_root = Path(os.environ["STARTUP_TEST_REPO_ROOT"])
if str(repo_root) not in sys.path:
    sys.path.insert(0, str(repo_root))

tmp_root = Path(os.environ["STARTUP_TEST_TMP_ROOT"])
data_dir = tmp_root / "data"
frontend_dir = tmp_root / "frontend"
watcher_dir = tmp_root / "myplan_watcher"
data_dir.mkdir(parents=True, exist_ok=True)
watcher_dir.mkdir(parents=True, exist_ok=True)

# 1. Block real backend/.env loading before backend.app.config is imported.
import dotenv

dotenv.load_dotenv = lambda *args, **kwargs: False

# 2. Guard subprocess.run so no real systemctl/xvfb-run call can ever execute.
subprocess_calls = []
_orig_subprocess_run = _subprocess.run


def _blocked_subprocess_run(*args, **kwargs):
    subprocess_calls.append({"args": [str(a) for a in args[0]] if args else []})
    raise AssertionError(f"Unexpected real subprocess.run call: {args!r}")


_subprocess.run = _blocked_subprocess_run

# 3. Import config and immediately redirect all filesystem paths to temp dirs.
import backend.app.config as portal_config

portal_config.DATA_DIR = data_dir
portal_config.DB_PATH = data_dir / "dashboard.db"
portal_config.STUDIO_OUTPUT_DIR = data_dir / "studio_outputs"
portal_config.STUDIO_INPUT_DIR = data_dir / "studio_inputs"
portal_config.FRONTEND_DIR = frontend_dir

# 4. Isolate myplan_watcher cadence paths before main.py / routers import them.
import scripts.myplan_watcher.cadence as watcher_cadence

watcher_cadence.DATA_DIR = watcher_dir
watcher_cadence.DB = watcher_dir / "windows.db"
watcher_cadence.STATE_FILE = watcher_dir / "state.json"

mode = os.environ["STARTUP_TEST_MODE"]


def _inspect_db() -> dict:
    from sqlalchemy import text
    from backend.app.database import engine

    db_file = portal_config.DB_PATH
    with engine.connect() as sa_conn:
        journal_mode = sa_conn.execute(text("PRAGMA journal_mode;")).fetchone()[0]
        foreign_keys = sa_conn.execute(text("PRAGMA foreign_keys;")).fetchone()[0]
        integrity = sa_conn.execute(text("PRAGMA integrity_check;")).fetchone()[0]
        fk_violations = sa_conn.execute(text("PRAGMA foreign_key_check;")).fetchall()
    conn = sqlite3.connect(db_file)
    try:
        services = [
            {"id": r[0], "slug": r[1], "tier": r[2], "status": r[3]}
            for r in conn.execute(
                "SELECT id, slug, tier, status FROM services ORDER BY id ASC;"
            ).fetchall()
        ]
        users = [
            {"id": r[0], "username": r[1], "role": r[2], "user_tag": r[3]}
            for r in conn.execute(
                "SELECT id, username, role, user_tag FROM users ORDER BY id ASC;"
            ).fetchall()
        ]
        grants = [
            {
                "user_id": r[0],
                "unlocked_tier": r[1],
                "unlocked_service_slug": r[2],
                "source_code": r[3],
            }
            for r in conn.execute(
                "SELECT user_id, unlocked_tier, unlocked_service_slug, source_code "
                "FROM user_permissions ORDER BY id ASC;"
            ).fetchall()
        ]
        codes = [
            {"code": r[0], "is_active": bool(r[1])}
            for r in conn.execute(
                "SELECT code, is_active FROM activation_codes ORDER BY id ASC;"
            ).fetchall()
        ]
        note_count = conn.execute("SELECT COUNT(*) FROM node_notes;").fetchone()[0]
    finally:
        conn.close()
    return {
        "db_exists": db_file.exists(),
        "journal_mode": str(journal_mode).lower(),
        "foreign_keys": int(foreign_keys),
        "fk_violations": len(fk_violations),
        "integrity": str(integrity).lower(),
        "services": services,
        "users": users,
        "grants": grants,
        "codes": codes,
        "note_count": int(note_count),
    }


if mode == "seed":
    import backend.seed_data as seed_data
    from backend.app.database import SessionLocal
    from backend.app.models import User
    from backend.app.security import verify_password

    seed_data.seed(include_demo=False, revoke_demo_codes=True)
    result = _inspect_db()

    check_pwd = os.environ.get("STARTUP_TEST_CHECK_ADMIN_PASSWORD", "")
    with SessionLocal() as db:
        admin = db.query(User).filter(User.role == "admin").first()
        result["admin_password_matches"] = (
            bool(admin and verify_password(check_pwd, admin.password_hash))
            if check_pwd
            else None
        )
    result["subprocess_calls"] = subprocess_calls
    print(json.dumps(result, ensure_ascii=False))

elif mode == "mutate_user_state":
    from backend.app.database import SessionLocal
    from backend.app.models import ActivationCode, PermissionGrant, ScheduledTask, User
    from backend.app.security import hash_password

    new_admin_pwd = os.environ["STARTUP_TEST_NEW_ADMIN_PASSWORD"]
    with SessionLocal() as db:
        admin = db.query(User).filter(User.role == "admin").first()
        assert admin is not None, "Expected seeded admin user"
        admin.password_hash = hash_password(new_admin_pwd)

        alice = User(
            username="alice_custom",
            password_hash=hash_password("AliceStrongPass!2026"),
            role="user",
            user_tag="大学",
        )
        db.add(alice)
        db.flush()

        db.add(
            ActivationCode(
                code="CUSTOM-NON-DEMO-01",
                description="Custom non-demo code",
                grant_tier="<=12+",
                max_uses=5,
                used_count=1,
                is_active=True,
            )
        )
        db.add_all(
            [
                PermissionGrant(
                    user_id=alice.id,
                    unlocked_tier="<=12+",
                    unlocked_service_slug=None,
                    source_code="CUSTOM-NON-DEMO-01",
                ),
                PermissionGrant(
                    user_id=alice.id,
                    unlocked_tier=None,
                    unlocked_service_slug="cwam",
                    source_code="ADMIN:manual",
                ),
            ]
        )
        db.add(
            ScheduledTask(
                trigger_type="cron",
                run_at="30 23 * * *",
                timezone="Australia/Sydney",
                room_id="wxid_fake_room",
                room_name="SmokeRoom",
                task_type="text",
                content="Smoke scheduled reminder",
                fallback_bark=True,
                status="PENDING",
            )
        )
        db.commit()
    print(json.dumps({"ok": True, "subprocess_calls": subprocess_calls}))

elif mode == "lifespan_smoke":
    import httpx
    import backend.app.services.scheduler as scheduler_mod
    import backend.app.services.task_scheduler as task_scheduler_mod

    # Mock systemd unit trigger & outbound HTTP client before importing main.
    systemd_triggers = []

    def _fake_systemd_trigger(unit: str):
        systemd_triggers.append(unit)
        return True, "mock_triggered"

    scheduler_mod.start_systemd_unit = _fake_systemd_trigger
    scheduler_mod.portal_scheduler._trigger_fn = _fake_systemd_trigger

    outbound_requests = []

    def _mock_outbound_handler(request: httpx.Request) -> httpx.Response:
        outbound_requests.append(
            {"method": request.method, "url": str(request.url)}
        )
        return httpx.Response(200, json={"ok": True})

    task_scheduler_mod.task_scheduler._http_client_factory = (
        lambda timeout: httpx.AsyncClient(
            transport=httpx.MockTransport(_mock_outbound_handler),
            timeout=timeout,
        )
    )

    # Import backend.app.main AFTER all isolation & mocks are in place.
    import backend.app.main as main_mod

    async def _run_smoke() -> dict:
        out = {}
        async with main_mod.app.router.lifespan_context(main_mod.app):
            await asyncio.sleep(0.05)

            ps = scheduler_mod.portal_scheduler
            ts = task_scheduler_mod.task_scheduler
            out["during_lifespan"] = {
                "portal_scheduler_running": bool(ps._running),
                "portal_scheduler_has_task": ps._task is not None and not ps._task.done(),
                "cwam_registered": ps.get_job_status("cwam") is not None,
                "task_scheduler_running": bool(ts.is_running),
                "restored_job_count": len(ts._scheduler.get_jobs()) if ts._scheduler else 0,
            }

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=main_mod.app),
                base_url="http://portal.test",
            ) as client:
                home = await client.get("/")
                static_urls = sorted(
                    set(re.findall(r'(?:href|src)=["\'](/static/[^"\'?]+)', home.text))
                )
                static_results = {}
                for asset_url in static_urls:
                    r_asset = await client.get(asset_url)
                    static_results[asset_url] = {
                        "status_code": r_asset.status_code,
                        "content_type": r_asset.headers.get("content-type", ""),
                        "length": len(r_asset.content),
                    }

                health = await client.get("/api/v1/notify/health")
                services = await client.get("/api/services")
                admin_users = await client.get("/api/admin/users")
                admin_services = await client.get("/api/admin/services")
                admin_schema = await client.get("/api/native/admin-schema")
                desc_hidden = await client.get("/api/native/descriptor/novel-reader")
                desc_missing = await client.get("/api/native/descriptor/does-not-exist-smoke")
                cwam = await client.get("/api/v1/cwam")
                go_hidden = await client.get("/go/novel-reader", follow_redirects=False)
                app_hidden = await client.get("/apps/novel-reader")
                tasks_list = await client.get("/api/tasks")
                wxbot_status = await client.get("/api/wxbot/status")
                notify_logs = await client.get("/api/v1/notify/logs")
                notify_post = await client.post(
                    "/api/v1/notify",
                    json={"source": "smoke", "level": "info", "title": "t", "body": "b"},
                )
                missing_api = await client.get("/api/nonexistent-smoke-route")
                missing_page = await client.get("/nonexistent-smoke-page")

                out["responses"] = {
                    "home": {
                        "status_code": home.status_code,
                        "content_type": home.headers.get("content-type", ""),
                        "has_title": "<title>Pi 5 Portal</title>" in home.text,
                    },
                    "static_assets": static_results,
                    "notify_health": {
                        "status_code": health.status_code,
                        "json": health.json(),
                    },
                    "services": {
                        "status_code": services.status_code,
                        "json": services.json(),
                    },
                    "restricted": {
                        "admin_users": {"status": admin_users.status_code, "json": admin_users.json()},
                        "admin_services": {"status": admin_services.status_code, "json": admin_services.json()},
                        "admin_schema": {"status": admin_schema.status_code, "json": admin_schema.json()},
                        "desc_hidden": {"status": desc_hidden.status_code, "json": desc_hidden.json()},
                        "desc_missing": {"status": desc_missing.status_code, "json": desc_missing.json()},
                        "cwam": {"status": cwam.status_code, "json": cwam.json()},
                        "go_hidden": {"status": go_hidden.status_code},
                        "app_hidden": {"status": app_hidden.status_code},
                        "tasks": {"status": tasks_list.status_code, "json": tasks_list.json()},
                        "wxbot_status": {"status": wxbot_status.status_code, "json": wxbot_status.json()},
                        "notify_logs": {"status": notify_logs.status_code, "json": notify_logs.json()},
                        "notify_post": {"status": notify_post.status_code, "json": notify_post.json()},
                        "missing_api": {"status": missing_api.status_code, "json": missing_api.json()},
                        "missing_page": {
                            "status": missing_page.status_code,
                            "content_type": missing_page.headers.get("content-type", ""),
                            "has_404": "404" in missing_page.text,
                        },
                    },
                }

        # Allow any cancelled tasks to settle on the loop after lifespan exit.
        await asyncio.sleep(0.05)
        current = asyncio.current_task()
        lingering = [
            task.get_name()
            for task in asyncio.all_tasks()
            if task is not current and not task.done()
        ]
        ps = scheduler_mod.portal_scheduler
        ts = task_scheduler_mod.task_scheduler
        out["after_shutdown"] = {
            "portal_scheduler_running": bool(ps._running),
            "portal_scheduler_task_is_none": ps._task is None,
            "portal_scheduler_wakeup_is_none": ps._wakeup is None,
            "task_scheduler_running": bool(ts.is_running),
            "task_scheduler_is_none": ts._scheduler is None,
            "lingering_tasks": lingering,
            "subprocess_calls": subprocess_calls,
            "outbound_requests": outbound_requests,
            "systemd_triggers": systemd_triggers,
        }
        out["db_after_import"] = _inspect_db()
        return out

    result = asyncio.run(_run_smoke())
    print(json.dumps(result, ensure_ascii=False))
else:
    raise ValueError(f"Unsupported STARTUP_TEST_MODE: {mode}")
"""


def _prepare_temp_frontend(tmp_root: Path) -> Path:
    """Copy real frontend assets into a temp dir so StaticFiles works without touching repo fonts/."""
    fe_dir = tmp_root / "frontend"
    if fe_dir.exists():
        return fe_dir
    shutil.copytree(
        REAL_FRONTEND_DIR,
        fe_dir,
        ignore=shutil.ignore_patterns("fonts"),
    )
    return fe_dir


def _build_isolated_env(
    tmp_root: Path,
    mode: str,
    extra_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build a sanitized environment with fake credentials and zero production secrets."""
    keys_dir = tmp_root / "keys"
    novels_dir = tmp_root / "novels"
    keys_dir.mkdir(parents=True, exist_ok=True)
    novels_dir.mkdir(parents=True, exist_ok=True)

    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_root),
        "TMPDIR": str(tmp_root),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        "STARTUP_TEST_REPO_ROOT": str(REPO_ROOT),
        "STARTUP_TEST_TMP_ROOT": str(tmp_root),
        "STARTUP_TEST_MODE": mode,
        "DASHBOARD_SECRET_KEY": "a" * 64,
        "PORTAL_INIT_ADMIN_USER": "init_admin",
        "PORTAL_INIT_ADMIN_PASSWORD": "InitialStrongPass!2026",
        "PORTAL_SEED_DEMO": "",
        "PORTAL_REG_ANSWERS_JSON": "{}",
        "PORTAL_KEYS_DIR": str(keys_dir),
        "PORTAL_NOVELS_DIR": str(novels_dir),
        "PORTAL_COOKIE_SECURE": "0",
        "NOTIFY_API_KEY": "",
        "WXPUSHER_APP_TOKEN": "",
        "WXPUSHER_UID": "",
        "WECOM_CORP_ID": "",
        "WECOM_CORP_SECRET": "",
        "WECOM_AGENT_ID": "",
        "WECOM_TO_USER": "",
        "BARK_BASE_URL": "https://bark.invalid",
        "BARK_DEVICE_KEY": "",
        "WIN_WX_RELAY_URL": "",
        "WIN_WX_RELAY_TOKEN": "",
        "WIN_BOT_URL": "",
        "BOT_API_TOKEN": "",
    }
    if extra_env:
        env.update(extra_env)
    return env


def _run_harness(
    tmp_root: Path,
    mode: str,
    extra_env: dict[str, str] | None = None,
) -> dict:
    _prepare_temp_frontend(tmp_root)
    env = _build_isolated_env(tmp_root, mode, extra_env=extra_env)
    proc = subprocess.run(
        [sys.executable, "-c", _SUBPROCESS_HARNESS],
        cwd=str(tmp_root),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"Subprocess mode={mode} failed (rc={proc.returncode})\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    if not lines:
        raise AssertionError(f"Subprocess mode={mode} produced no JSON output")
    return json.loads(lines[-1])


class PortalStartupTests(unittest.TestCase):
    def _run_full_startup_cycle(self) -> dict:
        with tempfile.TemporaryDirectory(prefix="portal_startup_") as raw_dir:
            tmp_root = Path(raw_dir)

            # 1. First real initialization on an empty directory
            first = _run_harness(
                tmp_root,
                "seed",
                extra_env={
                    "STARTUP_TEST_CHECK_ADMIN_PASSWORD": "InitialStrongPass!2026"
                },
            )
            self.assertTrue(first["db_exists"])
            self.assertEqual(first["journal_mode"], "wal")
            self.assertEqual(first["foreign_keys"], 1)
            self.assertEqual(first["integrity"], "ok")
            self.assertEqual(first["subprocess_calls"], [])
            self.assertTrue(first["admin_password_matches"])

            first_slugs = [s["slug"] for s in first["services"]]
            self.assertGreater(len(first_slugs), 0)
            self.assertEqual(len(first_slugs), len(set(first_slugs)))
            for expected_slug in (
                "pi-status-note",
                "speedtest-node",
                "gemini-relay",
                "cwam",
                "story-studio",
                "novel-reader",
                "wxbot-scheduler",
            ):
                self.assertIn(expected_slug, first_slugs)

            usernames_1 = [u["username"] for u in first["users"]]
            self.assertEqual(usernames_1, ["init_admin"])
            self.assertEqual(first["codes"], [])
            self.assertEqual(first["note_count"], 2)

            # 2. Simulate post-init custom user, non-demo grants, updated admin password, and a scheduled task
            mutated = _run_harness(
                tmp_root,
                "mutate_user_state",
                extra_env={
                    "STARTUP_TEST_NEW_ADMIN_PASSWORD": "RotatedCustomAdmin!2026"
                },
            )
            self.assertTrue(mutated["ok"])
            self.assertEqual(mutated["subprocess_calls"], [])

            # 3. Second real initialization on the same database
            second = _run_harness(
                tmp_root,
                "seed",
                extra_env={
                    "STARTUP_TEST_CHECK_ADMIN_PASSWORD": "RotatedCustomAdmin!2026"
                },
            )
            self.assertEqual(second["subprocess_calls"], [])
            self.assertTrue(second["admin_password_matches"])

            second_slugs = [s["slug"] for s in second["services"]]
            self.assertEqual(second_slugs, first_slugs)
            self.assertEqual(len(second_slugs), len(set(second_slugs)))
            self.assertEqual(second["note_count"], first["note_count"])

            self.assertEqual(
                [u["username"] for u in second["users"]],
                ["init_admin", "alice_custom"],
            )
            self.assertEqual(
                second["codes"],
                [{"code": "CUSTOM-NON-DEMO-01", "is_active": True}],
            )
            self.assertEqual(
                [(g["unlocked_tier"], g["unlocked_service_slug"], g["source_code"]) for g in second["grants"]],
                [
                    ("<=12+", None, "CUSTOM-NON-DEMO-01"),
                    (None, "cwam", "ADMIN:manual"),
                ],
            )

            # 4. Full FastAPI lifespan enter -> API & static smoke -> lifespan exit
            smoke = _run_harness(tmp_root, "lifespan_smoke")

            during = smoke["during_lifespan"]
            self.assertTrue(during["portal_scheduler_running"])
            self.assertTrue(during["portal_scheduler_has_task"])
            self.assertTrue(during["cwam_registered"])
            self.assertTrue(during["task_scheduler_running"])
            self.assertEqual(during["restored_job_count"], 1)

            # Services remain unique after importing backend.app.main
            after_import_slugs = [s["slug"] for s in smoke["db_after_import"]["services"]]
            self.assertEqual(after_import_slugs, first_slugs)

            # Homepage & actual static assets referenced by frontend/index.html
            responses = smoke["responses"]
            home = responses["home"]
            self.assertEqual(home["status_code"], 200)
            self.assertIn("text/html", home["content_type"])
            self.assertTrue(home["has_title"])

            static_assets = responses["static_assets"]
            expected_assets = {
                "/static/css/style.css",
                "/static/js/appearance.js",
                "/static/js/api.js",
                "/static/js/clock.js",
                "/static/js/dashboard.js",
                "/static/js/auth.js",
            }
            self.assertTrue(expected_assets.issubset(set(static_assets.keys())))
            for asset_path, meta in static_assets.items():
                self.assertEqual(meta["status_code"], 200, msg=asset_path)
                self.assertGreater(meta["length"], 0, msg=asset_path)
                if asset_path.endswith(".css"):
                    self.assertIn("css", meta["content_type"].lower(), msg=asset_path)
                elif asset_path.endswith(".js"):
                    self.assertIn("javascript", meta["content_type"].lower(), msg=asset_path)

            # /api/v1/notify/health returns {"channels": list[str]}
            health = responses["notify_health"]
            self.assertEqual(health["status_code"], 200)
            self.assertIsInstance(health["json"], dict)
            self.assertIn("channels", health["json"])
            self.assertIsInstance(health["json"]["channels"], list)
            self.assertTrue(all(isinstance(ch, str) for ch in health["json"]["channels"]))
            self.assertEqual(health["json"]["channels"], [])

            # Anonymous /api/services exposes only public 6+ services
            svc_resp = responses["services"]
            self.assertEqual(svc_resp["status_code"], 200)
            visible_slugs = [
                card["slug"]
                for group in svc_resp["json"]["groups"]
                for card in group["services"]
            ]
            self.assertEqual(
                svc_resp["json"]["total_visible_services"], len(visible_slugs)
            )
            self.assertIn("pi-status-note", visible_slugs)
            self.assertIn("speedtest-node", visible_slugs)
            for restricted_slug in ("cwam", "story-studio", "novel-reader", "wxbot-scheduler"):
                self.assertNotIn(restricted_slug, visible_slugs)

            # Anonymous requests to restricted endpoints keep existing stealth/401 behavior
            restricted = responses["restricted"]
            self.assertEqual(restricted["admin_users"]["status"], 404)
            self.assertEqual(restricted["admin_users"]["json"], {"detail": "Not Found"})
            self.assertEqual(restricted["admin_services"]["status"], 404)
            self.assertEqual(restricted["admin_schema"]["status"], 404)
            self.assertEqual(restricted["desc_hidden"]["status"], 404)
            self.assertEqual(restricted["desc_missing"]["status"], 404)
            self.assertEqual(
                restricted["desc_hidden"]["json"], restricted["desc_missing"]["json"]
            )
            self.assertEqual(restricted["cwam"]["status"], 404)
            self.assertEqual(restricted["go_hidden"]["status"], 404)
            self.assertEqual(restricted["app_hidden"]["status"], 404)
            self.assertEqual(restricted["tasks"]["status"], 401)
            self.assertEqual(restricted["wxbot_status"]["status"], 401)
            self.assertEqual(restricted["notify_logs"]["status"], 401)
            self.assertEqual(restricted["notify_post"]["status"], 401)
            self.assertEqual(restricted["missing_api"]["status"], 404)
            self.assertEqual(restricted["missing_api"]["json"], {"detail": "Not Found"})
            self.assertEqual(restricted["missing_page"]["status"], 404)
            self.assertIn("text/html", restricted["missing_page"]["content_type"])
            self.assertTrue(restricted["missing_page"]["has_404"])

            # Lifespan shutdown leaves zero lingering schedulers/tasks and zero real external calls
            after = smoke["after_shutdown"]
            self.assertFalse(after["portal_scheduler_running"])
            self.assertTrue(after["portal_scheduler_task_is_none"])
            self.assertTrue(after["portal_scheduler_wakeup_is_none"])
            self.assertFalse(after["task_scheduler_running"])
            self.assertTrue(after["task_scheduler_is_none"])
            self.assertEqual(after["lingering_tasks"], [])
            self.assertEqual(after["subprocess_calls"], [])
            self.assertEqual(after["outbound_requests"], [])

            return {
                "service_slugs": first_slugs,
                "visible_slugs": visible_slugs,
                "static_assets": sorted(static_assets.keys()),
            }

    def test_empty_db_double_init_lifespan_smoke_and_clean_shutdown(self):
        repo_db = REPO_ROOT / "data" / "dashboard.db"
        repo_secret = REPO_ROOT / "data" / ".secret_key"
        repo_watcher = REPO_ROOT / "data" / "myplan_watcher"
        repo_fonts = REPO_ROOT / "frontend" / "fonts"
        preexisting = {
            "db": repo_db.exists(),
            "secret": repo_secret.exists(),
            "watcher": repo_watcher.exists(),
            "fonts": repo_fonts.exists(),
        }

        summary = self._run_full_startup_cycle()
        self.assertGreater(len(summary["service_slugs"]), 0)

        # Confirm the test never created runtime artifacts inside the repository tree.
        self.assertEqual(repo_db.exists(), preexisting["db"])
        self.assertEqual(repo_secret.exists(), preexisting["secret"])
        self.assertEqual(repo_watcher.exists(), preexisting["watcher"])
        self.assertEqual(repo_fonts.exists(), preexisting["fonts"])

    def test_notify_health_reports_configured_channel_types(self):
        with tempfile.TemporaryDirectory(prefix="portal_startup_health_") as raw_dir:
            tmp_root = Path(raw_dir)
            _run_harness(tmp_root, "seed")
            smoke = _run_harness(
                tmp_root,
                "lifespan_smoke",
                extra_env={"BARK_DEVICE_KEY": "fake_bark_device_key_smoke"},
            )
            health = smoke["responses"]["notify_health"]
            self.assertEqual(health["status_code"], 200)
            self.assertIsInstance(health["json"], dict)
            channels = health["json"]["channels"]
            self.assertIsInstance(channels, list)
            self.assertTrue(all(isinstance(ch, str) for ch in channels))
            self.assertEqual(channels, ["bark"])
            self.assertEqual(smoke["after_shutdown"]["lingering_tasks"], [])
            self.assertEqual(smoke["after_shutdown"]["subprocess_calls"], [])
            self.assertEqual(smoke["after_shutdown"]["outbound_requests"], [])

    def test_repeated_isolated_runs_are_independent(self):
        run_one = self._run_full_startup_cycle()
        run_two = self._run_full_startup_cycle()
        self.assertEqual(run_one, run_two)


if __name__ == "__main__":
    unittest.main()
