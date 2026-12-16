"""Unit and integration tests for APScheduler + SQLite scheduled tasks, AI prompt jobs & 3s Bark fallback."""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from backend.app import config, database
from backend.app.models import ScheduledTask, User
from backend.app.routers import tasks
from backend.app.security import create_signed_token
from backend.app.services import wxbot as wxbot_service
from backend.app.services.task_scheduler import TaskSchedulerService, job_id_for_task

BOT_TOKEN = "test-tasks-secret"
AUTH_HEADER = {"Authorization": f"Bearer {BOT_TOKEN}"}


class ScheduledTasksTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db_path = Path(folder.name) / "dashboard.db"
        self.engine = create_engine(f"sqlite:///{self.db_path}", connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)
        event.listen(self.engine, "connect", database._set_sqlite_pragma)
        database.Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)

        settings = patch.multiple(
            config,
            WIN_BOT_URL="http://winbot.test:8765",
            BOT_API_TOKEN=BOT_TOKEN,
            BARK_BASE_URL="https://bark.test",
            BARK_DEVICE_KEY="bark-key-123",
            BARK_SOUND="bell",
        )
        settings.start()
        self.addCleanup(settings.stop)

        self.http_handler = lambda _req: httpx.Response(200, json={"code": 200})

        def make_client(timeout: float):
            return httpx.AsyncClient(
                transport=httpx.MockTransport(lambda req: self.http_handler(req)),
                timeout=timeout,
            )

        self.scheduler = TaskSchedulerService(
            session_factory=self.session,
            http_client_factory=make_client,
        )
        self.scheduler.start()
        self.addCleanup(self.scheduler.shutdown)

        def test_db():
            with self.session() as db:
                yield db

        self.app = FastAPI()
        self.app.include_router(tasks.router)
        self.app.dependency_overrides[database.get_db] = test_db
        self.app.dependency_overrides[tasks.get_task_scheduler] = lambda: self.scheduler
        self.api = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://portal.test",
        )

    async def asyncTearDown(self):
        await self.api.aclose()

    async def test_auth_crud_ai_fields_and_update(self):
        future = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(timespec="seconds")
        payload = {
            "trigger_type": "once",
            "run_at": future,
            "room_id": "wxid_8zh3cya18qsx12",
            "room_name": "Billy",
            "timezone": "Australia/Sydney",
            "content": "记得吃晚饭",
            "fallback_bark": True,
        }

        # Unauthorized
        self.assertEqual((await self.api.get("/api/tasks")).status_code, 401)
        self.assertEqual((await self.api.post("/api/tasks", json=payload)).status_code, 401)

        # Create default text once task via BOT_API_TOKEN
        res = await self.api.post("/api/tasks", headers=AUTH_HEADER, json=payload)
        self.assertEqual(res.status_code, 201)
        created = res.json()
        self.assertEqual(created["status"], "PENDING")
        self.assertEqual(created["room_name"], "Billy")
        self.assertEqual(created["timezone"], "Australia/Sydney")
        self.assertEqual(created["task_type"], "text")
        self.assertEqual(created["format_spec"], "")
        self.assertEqual(created["sources"], "")
        self.assertIsNotNone(created["next_run_time"])

        # Create ai_prompt cron task via Admin cookie
        with self.session() as db:
            admin = User(username="admin", password_hash="unused", role="admin")
            db.add(admin)
            db.commit()
            self.api.cookies.set(config.SESSION_COOKIE_NAME, create_signed_token({"user_id": admin.id}))

        cron_res = await self.api.post(
            "/api/tasks",
            json={
                "trigger_type": "cron",
                "run_at": "30 9 * * *",
                "room_id": "family@chatroom",
                "room_name": "家人群",
                "task_type": "ai_prompt",
                "content": "每日澳元兑人民币汇率简报",
                "format_spec": "分条列出、不带多余寒暄、保留两位小数",
                "sources": "XE / Google 实时汇率、中行现汇卖出价",
            },
        )
        self.assertEqual(cron_res.status_code, 201)
        cron_task = cron_res.json()
        cron_id = cron_task["id"]
        self.assertEqual(cron_task["room_name"], "家人群")
        self.assertEqual(cron_task["task_type"], "ai_prompt")
        self.assertEqual(cron_task["format_spec"], "分条列出、不带多余寒暄、保留两位小数")
        self.assertEqual(cron_task["sources"], "XE / Google 实时汇率、中行现汇卖出价")

        # Update via PUT and verify APScheduler job syncs to new schedule
        old_next = self.scheduler.get_next_run_time(cron_id)
        upd_res = await self.api.put(
            f"/api/tasks/{cron_id}",
            json={
                "trigger_type": "cron",
                "run_at": "0 20 * * *",
                "room_id": "vip@chatroom",
                "room_name": "VIP 群",
                "task_type": "ai_prompt",
                "content": "晚间汇率与新闻摘要",
                "format_spec": "三行以内，带涨跌幅",
                "sources": "XE、中行现汇卖出价",
                "fallback_bark": False,
            },
        )
        self.assertEqual(upd_res.status_code, 200)
        updated = upd_res.json()
        self.assertEqual(updated["run_at"], "0 20 * * *")
        self.assertEqual(updated["room_id"], "vip@chatroom")
        self.assertEqual(updated["room_name"], "VIP 群")
        self.assertEqual(updated["content"], "晚间汇率与新闻摘要")
        self.assertEqual(updated["format_spec"], "三行以内，带涨跌幅")
        self.assertFalse(updated["fallback_bark"])
        self.assertNotEqual(self.scheduler.get_next_run_time(cron_id), old_next)

        # Partial update via PATCH with list[str] sources, room_name, and timezone
        patch_res = await self.api.patch(
            f"/api/tasks/{cron_id}",
            json={
                "room_name": "松江区睡觉集中营",
                "timezone": "Asia/Shanghai",
                "sources": ["Google Finance 实时汇率", "XE"],
            },
        )
        self.assertEqual(patch_res.status_code, 200)
        self.assertEqual(patch_res.json()["room_name"], "松江区睡觉集中营")
        self.assertEqual(patch_res.json()["timezone"], "Asia/Shanghai")
        self.assertEqual(patch_res.json()["sources"], ["Google Finance 实时汇率", "XE"])
        self.assertEqual(patch_res.json()["content"], "晚间汇率与新闻摘要")

        # Invalid cron / timezone -> 422
        bad = await self.api.post(
            "/api/tasks",
            json={"trigger_type": "cron", "run_at": "not-a-cron", "content": "x"},
        )
        self.assertEqual(bad.status_code, 422)
        bad_tz = await self.api.post(
            "/api/tasks",
            json={"trigger_type": "cron", "run_at": "0 9 * * *", "timezone": "Mars/Olympus", "content": "x"},
        )
        self.assertEqual(bad_tz.status_code, 422)
        bad_upd = await self.api.put(
            f"/api/tasks/{cron_id}",
            json={"run_at": "invalid-cron"},
        )
        self.assertEqual(bad_upd.status_code, 422)

        # List tasks
        listed = (await self.api.get("/api/tasks")).json()
        self.assertEqual(listed["total"], 2)

        # Delete removes from DB and APScheduler
        del_res = await self.api.delete(f"/api/tasks/{cron_id}")
        self.assertEqual(del_res.status_code, 200)
        self.assertIsNone(self.scheduler.get_next_run_time(cron_id))
        self.assertEqual((await self.api.delete(f"/api/tasks/{cron_id}")).status_code, 404)

    async def test_legacy_sqlite_schema_migration(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        legacy_path = Path(folder.name) / "legacy.db"
        with sqlite3.connect(legacy_path) as conn:
            conn.execute(
                """
                CREATE TABLE scheduled_tasks (
                    id INTEGER PRIMARY KEY,
                    trigger_type VARCHAR(16) NOT NULL,
                    run_at VARCHAR(64) NOT NULL,
                    room_id VARCHAR(128),
                    content TEXT NOT NULL,
                    fallback_bark BOOLEAN NOT NULL DEFAULT 1,
                    status VARCHAR(32) NOT NULL DEFAULT 'PENDING',
                    created_at DATETIME NOT NULL
                )
                """
            )
            conn.execute(
                "INSERT INTO scheduled_tasks (trigger_type, run_at, room_id, content, fallback_bark, status, created_at) "
                "VALUES ('cron', '0 9 * * *', 'wxid_8zh3cya18qsx12', 'legacy task', 1, 'PENDING', '2026-12-16 00:00:00')"
            )
            conn.commit()

        legacy_engine = create_engine(f"sqlite:///{legacy_path}", connect_args={"check_same_thread": False})
        self.addCleanup(legacy_engine.dispose)
        with patch.object(database, "engine", legacy_engine):
            database.ensure_schema_migrations()

        with sqlite3.connect(legacy_path) as conn:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(scheduled_tasks)").fetchall()}
            self.assertTrue({"task_type", "format_spec", "sources", "room_name", "timezone"}.issubset(cols))
            row = conn.execute(
                "SELECT task_type, format_spec, sources, room_name, timezone FROM scheduled_tasks"
            ).fetchone()
            self.assertEqual(row, ("text", "", "", "Billy", "Australia/Sydney"))

    async def test_restore_from_sqlite_after_restart(self):
        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(timespec="seconds")
        with self.session() as db:
            pending_once = ScheduledTask(
                trigger_type="once", run_at=future, room_id="r1", content="pending", status="PENDING"
            )
            done_once = ScheduledTask(
                trigger_type="once", run_at=future, room_id="r1", content="done", status="SENT_WECHAT"
            )
            active_cron = ScheduledTask(
                trigger_type="cron", run_at="0 8 * * *", room_id="r2", content="daily", status="SENT_WECHAT"
            )
            db.add_all([pending_once, done_once, active_cron])
            db.commit()
            ids = (pending_once.id, done_once.id, active_cron.id)

        # Simulate process restart with a fresh TaskSchedulerService
        fresh = TaskSchedulerService(session_factory=self.session)
        restored = fresh.start()
        try:
            self.assertEqual(restored, 2)
            self.assertIsNotNone(fresh._scheduler.get_job(job_id_for_task(ids[0])))
            self.assertIsNone(fresh._scheduler.get_job(job_id_for_task(ids[1])))
            self.assertIsNotNone(fresh._scheduler.get_job(job_id_for_task(ids[2])))
        finally:
            fresh.shutdown()

    async def test_execute_wechat_200_and_202_ai_prompt_payload(self):
        calls = []

        def handler(request: httpx.Request):
            body = json.loads(request.content)
            calls.append((request.url.host, request.url.path, body))
            status_code = 202 if body.get("task_type") == "ai_prompt" else 200
            return httpx.Response(status_code, json={"ok": True})

        self.http_handler = handler
        with self.session() as db:
            t_text = ScheduledTask(
                trigger_type="once",
                run_at=datetime.now(timezone.utc).isoformat(),
                room_id="wxid_group_1",
                room_name="测试群 1",
                task_type="text",
                content="开会啦",
                fallback_bark=True,
                status="PENDING",
            )
            t_ai = ScheduledTask(
                trigger_type="cron",
                run_at="0 9 * * *",
                room_id="wxid_group_2",
                room_name="测试群 2",
                task_type="ai_prompt",
                content="播报今日悉尼天气与澳元汇率",
                format_spec="分条列出、保留两位小数",
                sources=json.dumps(["BOM", "XE 实时汇率"], ensure_ascii=False),
                fallback_bark=True,
                status="PENDING",
            )
            db.add_all([t_text, t_ai])
            db.commit()
            ids = (t_text.id, t_ai.id)

        self.assertEqual(await self.scheduler.execute_task(ids[0]), "SENT_WECHAT")
        self.assertEqual(await self.scheduler.execute_task(ids[1]), "SENT_WECHAT")
        self.assertEqual(
            calls,
            [
                (
                    "winbot.test",
                    "/send",
                    {
                        "room_id": "wxid_group_1",
                        "task_type": "text",
                        "content": "开会啦",
                        "format_spec": "",
                        "sources": "",
                    },
                ),
                (
                    "winbot.test",
                    "/send",
                    {
                        "room_id": "wxid_group_2",
                        "task_type": "ai_prompt",
                        "content": "播报今日悉尼天气与澳元汇率",
                        "format_spec": "分条列出、保留两位小数",
                        "sources": ["BOM", "XE 实时汇率"],
                    },
                ),
            ],
        )
        with self.session() as db:
            self.assertEqual(db.get(ScheduledTask, ids[0]).status, "SENT_WECHAT")
            self.assertEqual(db.get(ScheduledTask, ids[1]).status, "SENT_WECHAT")

    async def test_execute_fallback_to_bark_on_503_timeout_and_connect_error(self):
        bark_bodies = []

        # Case 1: HTTP 503 (Game Mode / paused)
        def on_503(request: httpx.Request):
            if request.url.host == "winbot.test":
                return httpx.Response(503, json={"detail": "game_mode"})
            bark_bodies.append(json.loads(request.content)["body"])
            return httpx.Response(200, json={"code": 200})

        self.http_handler = on_503
        with self.session() as db:
            t1 = ScheduledTask(
                trigger_type="once", run_at=datetime.now(timezone.utc).isoformat(),
                room_id="g1", content="游戏降级测试", fallback_bark=True, status="PENDING",
            )
            t2 = ScheduledTask(
                trigger_type="once", run_at=datetime.now(timezone.utc).isoformat(),
                room_id="g2", task_type="ai_prompt", content="超时降级测试", fallback_bark=True, status="PENDING",
            )
            t3 = ScheduledTask(
                trigger_type="once", run_at=datetime.now(timezone.utc).isoformat(),
                room_id="g3", content="离线降级测试", fallback_bark=True, status="PENDING",
            )
            t4 = ScheduledTask(
                trigger_type="once", run_at=datetime.now(timezone.utc).isoformat(),
                room_id="", content="仅 Bark 测试", fallback_bark=True, status="PENDING",
            )
            db.add_all([t1, t2, t3, t4])
            db.commit()
            ids = [t1.id, t2.id, t3.id, t4.id]

        self.assertEqual(await self.scheduler.execute_task(ids[0]), "FALLBACK_BARK")

        # Case 2: Timeout (>3s, sped up in test to 0.05s)
        async def on_timeout(request: httpx.Request):
            if request.url.host == "winbot.test":
                await asyncio.Event().wait()
            bark_bodies.append(json.loads(request.content)["body"])
            return httpx.Response(200, json={"code": 200})

        self.http_handler = on_timeout
        with patch.object(wxbot_service, "WXBOT_TIMEOUT_SECONDS", 0.05):
            self.assertEqual(await self.scheduler.execute_task(ids[1]), "FALLBACK_BARK")

        # Case 3: Connection refused
        def on_refused(request: httpx.Request):
            if request.url.host == "winbot.test":
                raise httpx.ConnectError("refused")
            bark_bodies.append(json.loads(request.content)["body"])
            return httpx.Response(200, json={"code": 200})

        self.http_handler = on_refused
        self.assertEqual(await self.scheduler.execute_task(ids[2]), "FALLBACK_BARK")

        # Case 4: Empty room_id -> direct Bark
        self.assertEqual(await self.scheduler.execute_task(ids[3]), "FALLBACK_BARK")

        self.assertEqual(
            bark_bodies,
            [
                "[定时任务兜底] 游戏降级测试",
                "[定时任务兜底] 超时降级测试",
                "[定时任务兜底] 离线降级测试",
                "仅 Bark 测试",
            ],
        )
        with self.session() as db:
            for tid in ids:
                self.assertEqual(db.get(ScheduledTask, tid).status, "FALLBACK_BARK")
