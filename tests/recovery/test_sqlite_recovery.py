"""Offline SQLite WAL backup, corruption, and isolated recovery drill tests.

Entry point:
    python -m unittest discover -s tests/recovery -v

Isolation guarantees:
- Sets DASHBOARD_SECRET_KEY before importing backend.app.* so config.py never
  writes to the repository's real data/.secret_key.
- Never imports backend.app.main (which triggers module-level table creation on
  the default engine).
- Uses temporary SQLite WAL databases, synthetic media directories, fake
  credentials, and HTTPX ASGITransport/MockTransport doubles.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

# Isolate secret key BEFORE importing backend.app.config so real data/ is untouched.
os.environ.setdefault(
    "DASHBOARD_SECRET_KEY",
    "recovery-drill-isolated-test-secret-key-000000000000000000000000",
)

from fastapi import FastAPI
import httpx
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from backend.app import config, database
from backend.app.models import (
    ActivationCode,
    Note,
    NotificationLog,
    PermissionGrant,
    ScheduledTask,
    Service,
    User,
    utc_now,
)
from backend.app.routers import auth, notify, services, tasks
from backend.app.security import hash_password
from backend.app.services.task_scheduler import TaskSchedulerService, job_id_for_task
from tests.recovery import drill


BOT_TOKEN = "recovery-drill-bot-token"
NOTIFY_KEY = "recovery-drill-notify-key"


def _create_isolated_engine(db_path: Path):
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 15},
    )
    event.listen(engine, "connect", database._set_sqlite_pragma)
    database.Base.metadata.create_all(engine)
    return engine


def _seed_portal_business_data(session_factory) -> dict[str, str]:
    """Populate realistic accounts, permissions, services, tasks, logs, and notes."""
    future = (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat(timespec="seconds")
    with session_factory() as db:
        admin_user = User(
            username="rec_admin",
            password_hash=hash_password("AdminPass!2026"),
            role="admin",
            user_tag="管理员",
            ai_daily_limit=-1,
            ai_used_today=0,
            ai_rpm_limit=60,
        )
        member_user = User(
            username="rec_member",
            password_hash=hash_password("MemberPass!2026"),
            role="user",
            user_tag="大学",
            ai_daily_limit=50,
            ai_used_today=4,
            ai_rpm_limit=10,
        )
        db.add_all([admin_user, member_user])
        db.flush()

        ac = ActivationCode(
            code="REC-TIER12-CODE",
            description="演练激活码",
            grant_tier="<=12+",
            grant_service_slug=None,
            max_uses=5,
            used_count=1,
            is_active=True,
        )
        grant = PermissionGrant(
            user_id=member_user.id,
            session_token=None,
            unlocked_tier="<=12+",
            unlocked_service_slug=None,
            source_code="REC-TIER12-CODE",
        )
        svc_public = Service(
            slug="pi-status-note",
            name="公告与便签",
            description="公共基础服务",
            icon="📋",
            tier="6+",
            target_url="/apps/pi-status-note",
            open_in_new_tab=False,
            sort_order=1,
            status="active",
            is_enabled=True,
        )
        svc_tier12 = Service(
            slug="cloud-dev-box",
            name="云端开发盒",
            description="12+ 受限服务",
            icon="💻",
            tier="12+",
            target_url="/apps/cloud-dev-box",
            open_in_new_tab=False,
            sort_order=2,
            status="active",
            is_enabled=True,
        )
        svc_tier18 = Service(
            slug="private-vault",
            name="私密专区服务",
            description="18+ 受限服务",
            icon="🔒",
            tier="18+",
            target_url="/apps/private-vault",
            open_in_new_tab=False,
            sort_order=3,
            status="active",
            is_enabled=True,
        )
        task_once = ScheduledTask(
            trigger_type="once",
            run_at=future,
            timezone="Australia/Sydney",
            room_id="wxid_drill_1",
            room_name="演练群",
            task_type="text",
            content="一次性演练提醒",
            fallback_bark=True,
            status="PENDING",
        )
        task_cron = ScheduledTask(
            trigger_type="cron",
            run_at="30 8 * * *",
            timezone="Australia/Sydney",
            room_id="wxid_drill_2",
            room_name="每日简报群",
            task_type="ai_prompt",
            content="每日演练简报",
            format_spec="三行摘要",
            sources=json.dumps(["演练源A"], ensure_ascii=False),
            fallback_bark=True,
            status="SENT_WECHAT",
        )
        log_entry = NotificationLog(
            source="recovery-drill",
            level="warning",
            title="演练预置告警",
            body="用于验证日志完整恢复",
            dedup_key="recovery-drill:seed",
            channels_requested=json.dumps(["bark"]),
            delivery_results=json.dumps({"bark": {"status": "sent", "attempts": 1, "reason": None}}),
            status="sent",
            created_at=utc_now(),
        )
        note = Note(
            title="演练预置便签",
            content="初始已提交便签内容",
            category="bulletin",
            priority="high",
            is_pinned=True,
            author="rec_admin",
        )
        db.add_all([ac, grant, svc_public, svc_tier12, svc_tier18, task_once, task_cron, log_entry, note])
        db.commit()
    return {"admin_password": "AdminPass!2026", "member_password": "MemberPass!2026"}


def _create_synthetic_media_tree(media_dir: Path) -> dict[str, drill.MediaFileEntry]:
    (media_dir / "studio_outputs").mkdir(parents=True, exist_ok=True)
    (media_dir / "novels" / "epoch6").mkdir(parents=True, exist_ok=True)
    (media_dir / "studio_outputs" / "draft_001.txt").write_text(
        "合成创作输出内容\n第二行\n", encoding="utf-8"
    )
    (media_dir / "novels" / "epoch6" / "001_sample.txt").write_text(
        "合成章节正文\n", encoding="utf-8"
    )
    (media_dir / "studio_outputs" / "cover.bin").write_bytes(b"\x89PNG\r\n\x1a\nDRILLMEDIA")
    return drill.capture_media_manifest(media_dir)


class SQLiteRecoveryDrillTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="pi_recovery_test_")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source_db = self.root / "source" / "dashboard.db"
        self.backup_db = self.root / "backups" / "dashboard.backup.db"
        self.restored_db = self.root / "restored" / "dashboard.restored.db"
        self.media_dir = self.root / "media"
        self.source_db.parent.mkdir(parents=True, exist_ok=True)

        self.source_engine = _create_isolated_engine(self.source_db)
        self.addCleanup(self.source_engine.dispose)
        self.source_session = sessionmaker(bind=self.source_engine)
        self.creds = _seed_portal_business_data(self.source_session)
        self.media_manifest = _create_synthetic_media_tree(self.media_dir)

    def _snapshot_db(self, db_path: Path) -> dict[str, list[tuple]]:
        conn = sqlite3.connect(str(db_path), timeout=15)
        try:
            return drill.extract_business_snapshot(conn)
        finally:
            conn.close()

    def test_wal_uncheckpointed_committed_data_captured_by_online_backup(self):
        # Checkpoint wave-1 seed data into the main DB file first so wave-2
        # commits can be cleanly isolated inside -wal.
        with sqlite3.connect(str(self.source_db), timeout=15) as ckpt_conn:
            ckpt_conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")

        # Hold a read transaction on the pre-wave-2 snapshot while disabling
        # autocheckpoint so new committed rows remain strictly inside -wal.
        reader = sqlite3.connect(str(self.source_db), timeout=15)
        self.addCleanup(reader.close)
        reader.execute("BEGIN;")
        reader.execute("SELECT COUNT(*) FROM users;").fetchone()

        writer = sqlite3.connect(str(self.source_db), timeout=15)
        self.addCleanup(writer.close)
        writer.execute("PRAGMA wal_autocheckpoint=0;")
        writer.execute("PRAGMA foreign_keys=ON;")
        ts = "2026-12-17 03:30:00"
        writer.execute(
            "INSERT INTO users (username, password_hash, role, user_tag, created_at, "
            "ai_daily_limit, ai_used_today, ai_rpm_limit, ai_last_reset) "
            "VALUES ('wal_only_user', 'hash_wal', 'user', '高中', ?, 30, 1, 5, ?)",
            (ts, ts),
        )
        wal_user_id = writer.execute(
            "SELECT id FROM users WHERE username='wal_only_user';"
        ).fetchone()[0]
        writer.execute(
            "INSERT INTO user_permissions (user_id, session_token, unlocked_tier, "
            "unlocked_service_slug, source_code, created_at) "
            "VALUES (?, NULL, '<=9+', NULL, 'WAL-GRANT', ?)",
            (wal_user_id, ts),
        )
        writer.execute(
            "INSERT INTO scheduled_tasks (trigger_type, run_at, timezone, room_id, room_name, "
            "task_type, content, format_spec, sources, fallback_bark, status, created_at) "
            "VALUES ('cron', '15 7 * * *', 'Australia/Sydney', 'wxid_wal', 'WAL群', 'text', "
            "'仅存在于WAL中的定时任务', '', '', 1, 'PENDING', ?)",
            (ts,),
        )
        writer.execute(
            "INSERT INTO notification_logs (source, level, title, body, dedup_key, "
            "channels_requested, delivery_results, status, created_at) "
            "VALUES ('wal-drill', 'critical', 'WAL告警', '尚未checkpoint的日志', 'wal:1', "
            "'[\"bark\"]', '{\"bark\":{\"status\":\"sent\"}}', 'sent', ?)",
            (ts,),
        )
        writer.commit()

        wal_file = Path(f"{self.source_db}-wal")
        self.assertTrue(wal_file.exists(), "Expected SQLite -wal sidecar to exist")
        self.assertGreater(wal_file.stat().st_size, 0, "Expected non-empty -wal with un-checkpointed commits")

        # Negative proof: a naive raw copy of dashboard.db WITHOUT -wal misses committed WAL rows.
        naive_copy = self.root / "naive_copy.db"
        shutil.copy2(self.source_db, naive_copy)
        with sqlite3.connect(str(naive_copy)) as naive_conn:
            naive_wal_users = naive_conn.execute(
                "SELECT username FROM users WHERE username='wal_only_user';"
            ).fetchall()
        self.assertEqual(
            naive_wal_users,
            [],
            "Precondition failed: committed WAL row unexpectedly already checkpointed into main DB",
        )

        expected_snapshot = drill.extract_business_snapshot(writer)

        # Online backup MUST capture all un-checkpointed committed WAL transactions.
        backup_res = drill.online_backup_sqlite(self.source_db, self.backup_db, pages=2)
        self.assertEqual(backup_res.integrity_check, ["ok"])
        self.assertEqual(backup_res.foreign_key_violations, [])

        restored_res = drill.restore_sqlite_to_isolated_path(
            self.backup_db,
            self.restored_db,
            source_db=self.source_db,
            expected_snapshot=expected_snapshot,
        )
        self.assertEqual(restored_res.integrity_check, ["ok"])
        self.assertEqual(restored_res.quick_check, ["ok"])
        self.assertEqual(restored_res.foreign_key_violations, [])
        self.assertEqual(restored_res.row_counts["users"], 3)
        self.assertEqual(restored_res.row_counts["user_permissions"], 2)
        self.assertEqual(restored_res.row_counts["scheduled_tasks"], 3)
        self.assertEqual(restored_res.row_counts["notification_logs"], 2)

        # Confirm media directory remained untouched.
        drill.verify_media_unchanged(self.media_manifest, self.media_dir)

    def test_concurrent_reads_and_writes_during_online_backup(self):
        baseline_snapshot = self._snapshot_db(self.source_db)

        backup_started = threading.Event()
        stop_workers = threading.Event()
        worker_errors: list[Exception] = []
        stats = {"reads": 0, "writes": 0, "progress_ticks": 0}

        def reader_worker():
            conn = sqlite3.connect(str(self.source_db), timeout=15)
            try:
                conn.execute("PRAGMA busy_timeout=15000;")
                while not stop_workers.is_set():
                    rows = conn.execute("SELECT id, username FROM users;").fetchall()
                    if len(rows) < 2:
                        raise AssertionError("Reader observed missing baseline users")
                    stats["reads"] += 1
            except Exception as exc:
                worker_errors.append(exc)
            finally:
                conn.close()

        def writer_worker():
            conn = sqlite3.connect(str(self.source_db), timeout=15)
            try:
                conn.execute("PRAGMA busy_timeout=15000;")
                conn.execute("PRAGMA foreign_keys=ON;")
                backup_started.wait(timeout=5)
                for idx in range(25):
                    ts = f"2026-12-17 03:31:{idx:02d}"
                    conn.execute(
                        "INSERT INTO notification_logs (source, level, title, body, dedup_key, "
                        "channels_requested, delivery_results, status, created_at) "
                        "VALUES ('concurrent-writer', 'info', ?, '并发写入正文', ?, '[\"bark\"]', "
                        "'{\"bark\":{\"status\":\"sent\"}}', 'sent', ?)",
                        (f"并发日志-{idx}", f"conc:{idx}", ts),
                    )
                    conn.commit()
                    stats["writes"] += 1
                    if stop_workers.is_set() and stats["writes"] >= 10:
                        break
            except Exception as exc:
                worker_errors.append(exc)
            finally:
                conn.close()

        def on_progress(_status: int, _remaining: int, _total: int):
            stats["progress_ticks"] += 1
            backup_started.set()

        t_read = threading.Thread(target=reader_worker, daemon=True)
        t_write = threading.Thread(target=writer_worker, daemon=True)
        t_read.start()
        t_write.start()
        try:
            drill.online_backup_sqlite(
                self.source_db,
                self.backup_db,
                pages=1,
                sleep=0.002,
                progress=on_progress,
            )
            t_write.join(timeout=10)
        finally:
            stop_workers.set()
            t_read.join(timeout=5)
            t_write.join(timeout=5)

        self.assertEqual(worker_errors, [], f"Concurrent workers raised errors: {worker_errors}")
        self.assertGreater(stats["progress_ticks"], 0)
        self.assertGreater(stats["reads"], 0)
        self.assertGreaterEqual(stats["writes"], 10)

        # Restore backup to isolated path and verify all pre-backup baseline rows
        # are present, integrity & FK checks pass, and live source DB is intact.
        restored = drill.restore_sqlite_to_isolated_path(
            self.backup_db,
            self.restored_db,
            source_db=self.source_db,
            expected_snapshot=baseline_snapshot,
            subset_match=True,
        )
        self.assertEqual(restored.integrity_check, ["ok"])
        self.assertEqual(restored.foreign_key_violations, [])

        source_after = drill.verify_database(self.source_db)
        self.assertEqual(source_after.integrity_check, ["ok"])
        self.assertEqual(source_after.row_counts["notification_logs"], 1 + stats["writes"])

    async def test_simulated_new_version_startup_failure_and_rollback_with_httpx_verification(self):
        expected_snapshot = self._snapshot_db(self.source_db)
        source_sha_before = drill.sha256_file(self.source_db)

        def simulated_new_version_boot(candidate_db: Path):
            # Simulate a breaking migration followed by startup failure.
            conn = sqlite3.connect(str(candidate_db))
            try:
                conn.execute("DROP TABLE scheduled_tasks;")
                conn.commit()
            finally:
                conn.close()
            raise RuntimeError("new version startup failed: incompatible scheduled_tasks schema")

        report = drill.run_simulated_upgrade_failure_and_rollback(
            source_db=self.source_db,
            backup_db=self.backup_db,
            restored_db=self.restored_db,
            media_dir=self.media_dir,
            new_version_boot=simulated_new_version_boot,
            expected_snapshot=expected_snapshot,
        )

        # Explicitly verify distinction between simulated rollback and real old-version boot.
        self.assertEqual(report.verification_mode, "simulated_rollback")
        self.assertFalse(report.real_old_version_boot_verified)
        self.assertIn("incompatible scheduled_tasks schema", report.new_version_error)
        self.assertEqual(report.media_files_verified, len(self.media_manifest))
        self.assertEqual(drill.sha256_file(self.source_db), source_sha_before)

        # Boot an isolated FastAPI app + TaskSchedulerService against the RESTORED DB
        # and verify auth, permissions, services, tasks, and notification logs via HTTPX.
        restored_engine = create_engine(
            f"sqlite:///{self.restored_db}",
            connect_args={"check_same_thread": False, "timeout": 15},
        )
        self.addCleanup(restored_engine.dispose)
        event.listen(restored_engine, "connect", database._set_sqlite_pragma)
        restored_session = sessionmaker(bind=restored_engine)

        settings_patch = patch.multiple(
            config,
            DATA_DIR=self.restored_db.parent,
            DB_PATH=self.restored_db,
            NOTIFY_API_KEY=NOTIFY_KEY,
            BOT_API_TOKEN=BOT_TOKEN,
            BARK_BASE_URL="https://bark.drill.test",
            BARK_DEVICE_KEY="fake-bark-key",
            WXPUSHER_APP_TOKEN="",
            WXPUSHER_UID="",
            WIN_BOT_URL="http://winbot.drill.test",
        )
        settings_patch.start()
        self.addCleanup(settings_patch.stop)

        def get_restored_db():
            with restored_session() as db:
                yield db

        def make_mock_client(timeout: float):
            return httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _req: httpx.Response(200, json={"code": 200})),
                timeout=timeout,
            )

        scheduler = TaskSchedulerService(
            session_factory=restored_session,
            http_client_factory=make_mock_client,
        )
        restored_jobs_count = scheduler.start()
        self.addCleanup(scheduler.shutdown)
        self.assertEqual(restored_jobs_count, 2)

        app = FastAPI()
        app.include_router(auth.router)
        app.include_router(services.router)
        app.include_router(tasks.router)
        app.include_router(notify.router)
        app.dependency_overrides[database.get_db] = get_restored_db
        app.dependency_overrides[tasks.get_task_scheduler] = lambda: scheduler

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://recovery.test",
        ) as client:
            # 1. Health endpoint
            health_res = await client.get("/api/v1/notify/health")
            self.assertEqual(health_res.status_code, 200)
            self.assertEqual(health_res.json(), {"channels": ["bark"]})

            # 2. Member login & permission boundary (<=12+ visible, 18+ hidden)
            login_res = await client.post(
                "/api/auth/login",
                json={"username": "rec_member", "password": self.creds["member_password"]},
            )
            self.assertEqual(login_res.status_code, 200)
            login_body = login_res.json()
            self.assertEqual(login_body["username"], "rec_member")
            self.assertEqual(login_body["unlocked_tiers"], ["6+", "9+", "12+"])

            svc_res = await client.get("/api/services")
            self.assertEqual(svc_res.status_code, 200)
            visible_slugs = [
                card["slug"]
                for group in svc_res.json()["groups"]
                for card in group["services"]
            ]
            self.assertIn("pi-status-note", visible_slugs)
            self.assertIn("cloud-dev-box", visible_slugs)
            self.assertNotIn("private-vault", visible_slugs)
            # Stealth 404 for unauthorized 18+ service still enforced
            self.assertEqual((await client.get("/go/private-vault")).status_code, 404)

            # 3. Tasks endpoint & scheduler job restoration
            tasks_res = await client.get(
                "/api/tasks",
                headers={"Authorization": f"Bearer {BOT_TOKEN}"},
            )
            self.assertEqual(tasks_res.status_code, 200)
            task_items = tasks_res.json()["items"]
            self.assertEqual(len(task_items), 2)
            for item in task_items:
                self.assertIsNotNone(scheduler._scheduler.get_job(job_id_for_task(item["id"])))

            # 4. Notification logs endpoint
            logs_res = await client.get(
                "/api/v1/notify/logs",
                headers={"X-Notify-Key": NOTIFY_KEY},
            )
            self.assertEqual(logs_res.status_code, 200)
            logs_body = logs_res.json()
            self.assertEqual(logs_body["total"], 1)
            self.assertEqual(logs_body["items"][0]["title"], "演练预置告警")

        # Media directory must still be completely untouched after full rollback & API checks.
        drill.verify_media_unchanged(self.media_manifest, self.media_dir)

    def test_corrupted_backup_fails_safely_without_overwriting_source_or_target(self):
        drill.online_backup_sqlite(self.source_db, self.backup_db)
        source_sha_before = drill.sha256_file(self.source_db)
        source_snapshot_before = self._snapshot_db(self.source_db)

        # Place a sentinel existing target file to prove failed restore does NOT overwrite it.
        existing_target = self.root / "restored" / "existing_target.db"
        existing_target.parent.mkdir(parents=True, exist_ok=True)
        existing_target.write_bytes(b"SENTINEL-KEEP-INTACT")
        target_sha_before = drill.sha256_file(existing_target)

        # Case 1: Truncated / byte-corrupted backup file
        corrupt_header = self.root / "backups" / "corrupt_header.db"
        shutil.copy2(self.backup_db, corrupt_header)
        with corrupt_header.open("r+b") as handle:
            handle.seek(0)
            handle.write(b"NOT-A-VALID-SQLITE-HEADER" * 4)

        with self.assertRaises(drill.RecoveryValidationError):
            drill.restore_sqlite_to_isolated_path(
                corrupt_header,
                existing_target,
                source_db=self.source_db,
            )

        # Case 2: Foreign-key violation injected into backup
        fk_broken = self.root / "backups" / "fk_broken.db"
        shutil.copy2(self.backup_db, fk_broken)
        with sqlite3.connect(str(fk_broken)) as conn:
            conn.execute("PRAGMA foreign_keys=OFF;")
            conn.execute(
                "INSERT INTO user_permissions (user_id, session_token, unlocked_tier, "
                "unlocked_service_slug, source_code, created_at) "
                "VALUES (999999, NULL, '18+', NULL, 'ORPHAN', '2026-12-17 00:00:00')"
            )
            conn.commit()

        with self.assertRaises(drill.RecoveryValidationError) as fk_ctx:
            drill.restore_sqlite_to_isolated_path(
                fk_broken,
                existing_target,
                source_db=self.source_db,
            )
        self.assertIn("foreign_key_check", str(fk_ctx.exception))

        # Case 3: Missing required core table
        missing_table = self.root / "backups" / "missing_table.db"
        shutil.copy2(self.backup_db, missing_table)
        with sqlite3.connect(str(missing_table)) as conn:
            conn.execute("PRAGMA foreign_keys=OFF;")
            conn.execute("DROP TABLE notification_logs;")
            conn.commit()

        with self.assertRaises(drill.RecoveryValidationError) as tbl_ctx:
            drill.restore_sqlite_to_isolated_path(
                missing_table,
                existing_target,
                source_db=self.source_db,
            )
        self.assertIn("Missing required tables", str(tbl_ctx.exception))

        # Case 4: Non-existent backup file
        with self.assertRaises(drill.RecoveryValidationError):
            drill.restore_sqlite_to_isolated_path(
                self.root / "backups" / "does_not_exist.db",
                existing_target,
                source_db=self.source_db,
            )

        # Verify source DB, existing target sentinel, staging cleanup, and media untouched.
        self.assertEqual(drill.sha256_file(self.source_db), source_sha_before)
        self.assertEqual(self._snapshot_db(self.source_db), source_snapshot_before)
        self.assertEqual(drill.sha256_file(existing_target), target_sha_before)
        self.assertFalse(existing_target.with_name(f".{existing_target.name}.restore.tmp").exists())
        drill.verify_media_unchanged(self.media_manifest, self.media_dir)

    def test_refuses_in_place_overwrite_of_source_or_real_data_dir(self):
        drill.online_backup_sqlite(self.source_db, self.backup_db)

        with self.assertRaises(drill.UnsafeTargetError):
            drill.restore_sqlite_to_isolated_path(
                self.backup_db,
                self.source_db,
                source_db=self.source_db,
            )

        with self.assertRaises(drill.UnsafeTargetError):
            drill.restore_sqlite_to_isolated_path(
                self.backup_db,
                self.backup_db,
                source_db=self.source_db,
            )

        with self.assertRaises(drill.UnsafeTargetError):
            drill.restore_sqlite_to_isolated_path(
                self.backup_db,
                drill.REAL_DATA_DIR / "dashboard.db",
                source_db=self.source_db,
            )

    def test_key_assertions_detect_data_loss_and_media_tampering(self):
        expected_snapshot = self._snapshot_db(self.source_db)
        drill.online_backup_sqlite(self.source_db, self.backup_db)

        # Tamper with a restored copy by deleting a scheduled task -> MUST fail verification.
        tampered_db = self.root / "tampered.db"
        shutil.copy2(self.backup_db, tampered_db)
        with sqlite3.connect(str(tampered_db)) as conn:
            conn.execute("DELETE FROM scheduled_tasks WHERE id = 1;")
            conn.commit()
        with self.assertRaises(drill.RecoveryValidationError) as db_ctx:
            drill.verify_database(tampered_db, expected_snapshot=expected_snapshot)
        self.assertIn("scheduled_tasks", str(db_ctx.exception))

        # Tamper with media directory -> MUST fail media verification.
        tampered_media = self.root / "tampered_media"
        shutil.copytree(self.media_dir, tampered_media)
        manifest_before = drill.capture_media_manifest(tampered_media)
        (tampered_media / "studio_outputs" / "draft_001.txt").write_text(
            "已被意外篡改\n", encoding="utf-8"
        )
        with self.assertRaises(drill.RecoveryValidationError) as media_ctx:
            drill.verify_media_unchanged(manifest_before, tampered_media)
        self.assertIn("Media file modified", str(media_ctx.exception))

        # Standalone CLI entry point runs cleanly and emits valid JSON report.
        stdout_buf = io.StringIO()
        with patch("sys.stdout", stdout_buf):
            rc = drill.main()
        self.assertEqual(rc, 0)
        cli_report = json.loads(stdout_buf.getvalue())
        self.assertEqual(cli_report["verification_mode"], "simulated_rollback")
        self.assertFalse(cli_report["real_old_version_boot_verified"])
        self.assertEqual(cli_report["restored_row_counts"]["node_notes"], 2)


if __name__ == "__main__":
    unittest.main()
