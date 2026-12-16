"""Offline tests for SQLite legacy schema migrations, production cleanup, and idempotency."""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from backend import seed_data
from backend.app import config, database
from backend.app.routers import auth, notify, services, tasks
from backend.app.security import verify_password
from backend.app.services.task_scheduler import TaskSchedulerService

FIXTURE_SQL = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "portal_migrations"
    / "legacy_portal_v1.sql"
)


def _create_legacy_db(db_path: Path, sql_path: Path = FIXTURE_SQL) -> None:
    sql_text = sql_path.read_text(encoding="utf-8")
    with sqlite3.connect(db_path) as conn:
        conn.executescript(sql_text)


def _snapshot_table(db_path: Path, table: str, order_by: str = "id") -> list[tuple]:
    with sqlite3.connect(db_path) as conn:
        return conn.execute(f"SELECT * FROM {table} ORDER BY {order_by}").fetchall()


class PortalMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.db_path = Path(self.folder.name) / "dashboard.db"
        _create_legacy_db(self.db_path)

        self.engine = create_engine(
            f"sqlite:///{self.db_path}",
            connect_args={"check_same_thread": False, "timeout": 15},
        )
        self.addCleanup(self.engine.dispose)
        event.listen(self.engine, "connect", database._set_sqlite_pragma)
        self.session_factory = sessionmaker(
            autocommit=False, autoflush=False, bind=self.engine
        )

        self.patches = [
            patch.object(database, "engine", self.engine),
            patch.object(database, "SessionLocal", self.session_factory),
            patch.object(seed_data, "engine", self.engine),
            patch.object(seed_data, "SessionLocal", self.session_factory),
            patch.dict(
                os.environ,
                {"PORTAL_INIT_ADMIN_PASSWORD": "RotatedProdPass!2026"},
                clear=False,
            ),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_legacy_db_production_upgrade_twice_and_integrity(self) -> None:
        # 1st production upgrade
        seed_data.seed(include_demo=False, revoke_demo_codes=True)

        tables = (
            "users",
            "services",
            "activation_codes",
            "user_permissions",
            "scheduled_tasks",
            "notification_logs",
            "node_notes",
            "registration_invites",
            "tunnel_routes",
            "tunnel_settings",
        )
        first_snapshots = {
            t: _snapshot_table(
                self.db_path,
                t,
                order_by="key" if t == "tunnel_settings" else "id",
            )
            for t in tables
        }

        # 2nd production upgrade (idempotency check)
        seed_data.seed(include_demo=False, revoke_demo_codes=True)
        second_snapshots = {
            t: _snapshot_table(
                self.db_path,
                t,
                order_by="key" if t == "tunnel_settings" else "id",
            )
            for t in tables
        }
        self.assertEqual(first_snapshots, second_snapshots)

        with sqlite3.connect(self.db_path) as conn:
            conn.execute("PRAGMA foreign_keys=ON;")

            # All expected tables exist
            existing_tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            for t in tables:
                self.assertIn(t, existing_tables)

            # SQLite structural & foreign key integrity checks
            self.assertEqual(
                conn.execute("PRAGMA integrity_check;").fetchall(), [("ok",)]
            )
            self.assertEqual(
                conn.execute("PRAGMA foreign_key_check;").fetchall(), []
            )

            # Users: schema, password_plain scrubbed, admin123 rotated, custom/normal preserved
            user_cols = {
                r[1] for r in conn.execute("PRAGMA table_info(users);").fetchall()
            }
            self.assertTrue(
                {
                    "user_tag",
                    "ai_daily_limit",
                    "ai_used_today",
                    "ai_rpm_limit",
                    "ai_last_reset",
                }.issubset(user_cols)
            )
            users_rows = conn.execute(
                "SELECT id, username, password_hash, password_plain, role, user_tag, "
                "ai_daily_limit, ai_used_today, ai_rpm_limit, ai_last_reset "
                "FROM users ORDER BY id"
            ).fetchall()
            self.assertEqual(len(users_rows), 4)
            by_user = {r[1]: r for r in users_rows}

            for uname, row in by_user.items():
                self.assertEqual(row[3], "", msg=f"{uname} password_plain not cleared")
                self.assertEqual(row[5], "普通")
                self.assertEqual(row[6], 50)
                self.assertEqual(row[7], 0)
                self.assertEqual(row[8], 10)
                self.assertEqual(row[9], "1970-01-01 00:00:00")

            # Legacy default admin123 rotated
            self.assertFalse(verify_password("admin123", by_user["admin"][2]))
            self.assertTrue(
                verify_password("RotatedProdPass!2026", by_user["admin"][2])
            )
            # Non-default admin password & normal user passwords preserved
            self.assertTrue(
                verify_password("CustomAdmin!2026", by_user["secadmin"][2])
            )
            self.assertTrue(verify_password("AlicePass!2026", by_user["alice"][2]))
            self.assertTrue(verify_password("BobPass!2026", by_user["bob"][2]))

            # Services: status column added, wxbot-scheduler inserted once, story/novel tier upgraded
            svc_cols = {
                r[1] for r in conn.execute("PRAGMA table_info(services);").fetchall()
            }
            self.assertIn("status", svc_cols)
            svc_rows = conn.execute(
                "SELECT id, slug, tier, status, is_enabled FROM services ORDER BY id"
            ).fetchall()
            slugs = [r[1] for r in svc_rows]
            self.assertEqual(len(slugs), len(set(slugs)))
            self.assertEqual(slugs.count("wxbot-scheduler"), 1)
            by_slug = {r[1]: r for r in svc_rows}
            self.assertEqual(by_slug["pi-status-note"][0], 1)
            self.assertEqual(by_slug["pi-status-note"][3], "active")
            self.assertEqual(by_slug["story-studio"][2], "18+")
            self.assertEqual(by_slug["novel-reader"][2], "18+")
            self.assertEqual(by_slug["music-stream"][4], 0)
            self.assertEqual(by_slug["wxbot-scheduler"][2], "15+")
            self.assertEqual(by_slug["wxbot-scheduler"][3], "active")

            # Activation codes: demo codes deactivated, normal used/active codes preserved
            ac_rows = conn.execute(
                "SELECT id, code, max_uses, used_count, is_active "
                "FROM activation_codes ORDER BY id"
            ).fetchall()
            self.assertEqual(
                ac_rows,
                [
                    (1, "PASS-18-UNLIMITED", -1, 2, 0),
                    (2, "PASS-12-ONETIME", 1, 1, 0),
                    (3, "FAMILY-USED-2026", 1, 1, 1),
                    (4, "FRIEND-CINEMA-VIP", 5, 2, 1),
                ],
            )

            # Permission grants: demo-redeemed grants revoked, normal grants preserved with exact PKs
            perm_rows = conn.execute(
                "SELECT id, user_id, session_token, unlocked_tier, unlocked_service_slug, source_code "
                "FROM user_permissions ORDER BY id"
            ).fetchall()
            self.assertEqual(
                perm_rows,
                [
                    (1, 3, None, "<=9+", None, "FAMILY-USED-2026"),
                    (3, 4, None, None, "midnight-cinema", "FRIEND-CINEMA-VIP"),
                ],
            )

            # Scheduled tasks: new columns + defaults + Billy backfill + DISABLED status preserved
            task_cols = {
                r[1]
                for r in conn.execute("PRAGMA table_info(scheduled_tasks);").fetchall()
            }
            self.assertTrue(
                {"task_type", "format_spec", "sources", "room_name", "timezone"}.issubset(
                    task_cols
                )
            )
            task_rows = conn.execute(
                "SELECT id, trigger_type, room_id, room_name, task_type, format_spec, "
                "sources, timezone, fallback_bark, status "
                "FROM scheduled_tasks ORDER BY id"
            ).fetchall()
            self.assertEqual(
                task_rows,
                [
                    (1, "cron", "wxid_8zh3cya18qsx12", "Billy", "text", "", "", "Australia/Sydney", 1, "PENDING"),
                    (2, "cron", "family@chatroom", "", "text", "", "", "Australia/Sydney", 1, "DISABLED"),
                    (3, "once", "vip@chatroom", "", "text", "", "", "Australia/Sydney", 0, "SENT_WECHAT"),
                ],
            )

            # Notification logs & node_notes preserved without duplication
            log_rows = conn.execute(
                "SELECT id, source, level, status FROM notification_logs ORDER BY id"
            ).fetchall()
            self.assertEqual(
                log_rows,
                [
                    (1, "myplan-watcher", "critical", "sent"),
                    (2, "deploy", "info", "sent"),
                ],
            )
            note_rows = conn.execute(
                "SELECT id, title, author FROM node_notes ORDER BY id"
            ).fetchall()
            self.assertEqual(note_rows, [(1, "旧节点备忘", "secadmin")])

            # Uniqueness & foreign-key constraint enforcement
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO users (username, password_hash, role, created_at) "
                    "VALUES ('alice', 'x', 'user', '2026-03-01 00:00:00')"
                )
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO services (slug, name, target_url, created_at) "
                    "VALUES ('wxbot-scheduler', 'dup', '/dup', '2026-03-01 00:00:00')"
                )
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO user_permissions (user_id, unlocked_tier, created_at) "
                    "VALUES (9999, '9+', '2026-03-01 00:00:00')"
                )

    def test_existing_wxbot_and_custom_room_name_not_overwritten(self) -> None:
        database.Base.metadata.create_all(bind=self.engine)
        database.ensure_schema_migrations()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "UPDATE scheduled_tasks SET room_name = '自定义Billy' "
                "WHERE room_id = 'wxid_8zh3cya18qsx12'"
            )
            conn.commit()

        # Re-run migrations twice
        database.ensure_schema_migrations()
        database.ensure_schema_migrations()

        with sqlite3.connect(self.db_path) as conn:
            wxbot_count = conn.execute(
                "SELECT COUNT(*) FROM services WHERE slug = 'wxbot-scheduler'"
            ).fetchone()[0]
            self.assertEqual(wxbot_count, 1)
            room_name = conn.execute(
                "SELECT room_name FROM scheduled_tasks WHERE room_id = 'wxid_8zh3cya18qsx12'"
            ).fetchone()[0]
            self.assertEqual(room_name, "自定义Billy")


class UpgradedPortalApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.db_path = Path(self.folder.name) / "dashboard.db"
        _create_legacy_db(self.db_path)

        self.engine = create_engine(
            f"sqlite:///{self.db_path}",
            connect_args={"check_same_thread": False, "timeout": 15},
        )
        self.addCleanup(self.engine.dispose)
        event.listen(self.engine, "connect", database._set_sqlite_pragma)
        self.session_factory = sessionmaker(
            autocommit=False, autoflush=False, bind=self.engine
        )

        with (
            patch.object(database, "engine", self.engine),
            patch.object(database, "SessionLocal", self.session_factory),
            patch.object(seed_data, "engine", self.engine),
            patch.object(seed_data, "SessionLocal", self.session_factory),
            patch.dict(
                os.environ,
                {"PORTAL_INIT_ADMIN_PASSWORD": "RotatedProdPass!2026"},
                clear=False,
            ),
        ):
            seed_data.seed(include_demo=False, revoke_demo_codes=True)
            seed_data.seed(include_demo=False, revoke_demo_codes=True)

        self.scheduler = TaskSchedulerService(session_factory=self.session_factory)

        def test_db():
            with self.session_factory() as db:
                yield db

        self.app = FastAPI()
        self.app.include_router(auth.router)
        self.app.include_router(services.router)
        self.app.include_router(tasks.router)
        self.app.include_router(notify.router)
        self.app.dependency_overrides[database.get_db] = test_db
        self.app.dependency_overrides[tasks.get_task_scheduler] = lambda: self.scheduler
        self.api = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://portal.test",
        )

    async def asyncTearDown(self) -> None:
        await self.api.aclose()

    async def test_upgraded_auth_services_tasks_and_notify_logs(self) -> None:
        # Legacy default admin123 rejected; rotated password accepted
        r_old_admin = await self.api.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin123"},
        )
        self.assertEqual(r_old_admin.status_code, 401)

        r_new_admin = await self.api.post(
            "/api/auth/login",
            headers={"X-Portal-Client": "native"},
            json={"username": "admin", "password": "RotatedProdPass!2026"},
        )
        self.assertEqual(r_new_admin.status_code, 200)
        admin_token = r_new_admin.json()["session_token"]
        admin_headers = {"Authorization": f"Bearer {admin_token}"}

        # Disabled/historical tasks and notification logs are readable after upgrade
        r_tasks = await self.api.get("/api/tasks", headers=admin_headers)
        self.assertEqual(r_tasks.status_code, 200)
        tasks_data = r_tasks.json()
        self.assertEqual(tasks_data["total"], 3)
        by_task_id = {item["id"]: item for item in tasks_data["items"]}
        self.assertEqual(by_task_id[1]["room_name"], "Billy")
        self.assertEqual(by_task_id[2]["status"], "DISABLED")
        self.assertEqual(by_task_id[3]["status"], "SENT_WECHAT")

        r_logs = await self.api.get("/api/v1/notify/logs", headers=admin_headers)
        self.assertEqual(r_logs.status_code, 200)
        self.assertEqual(r_logs.json()["total"], 2)

        # Normal user alice keeps FAMILY-USED-2026 (9+) but lost revoked PASS-18-UNLIMITED (18+)
        r_alice = await self.api.post(
            "/api/auth/login",
            headers={"X-Portal-Client": "native"},
            json={"username": "alice", "password": "AlicePass!2026"},
        )
        self.assertEqual(r_alice.status_code, 200)
        alice_headers = {"Authorization": f"Bearer {r_alice.json()['session_token']}"}
        r_svc = await self.api.get("/api/services", headers=alice_headers)
        self.assertEqual(r_svc.status_code, 200)
        svc_slugs = {
            svc["slug"]
            for grp in r_svc.json()["groups"]
            for svc in grp["services"]
        }
        self.assertIn("family-recipes", svc_slugs)
        self.assertNotIn("story-studio", svc_slugs)
        self.assertNotIn("novel-reader", svc_slugs)


if __name__ == "__main__":
    unittest.main()
