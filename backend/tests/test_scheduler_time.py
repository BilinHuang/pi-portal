"""Deterministic tests for scheduled task recovery, lifecycle, and Australia/Sydney DST handling.

Documented / pending policies (verified against APScheduler 3.11.3 and current project code):
- ScheduledTask has no `enabled`/`disabled` column or pause endpoint; `once` tasks with status !=
  'PENDING' are skipped on register/restore, while `cron` tasks are always restored by
  `restore_tasks()`. Disabling is currently implemented for `PortalScheduler` + `myplan_watcher`
  polling windows (`windows.enabled = 0`).
- Spring forward nonexistent local time (e.g. Australia/Sydney 2026-10-04 02:30): PEP 495 ZoneInfo
  + APScheduler 3.11.3 resolves it to 2026-10-03T16:30:00Z (03:30+11:00) and fires once.
- Autumn fall-back repeated local time (e.g. Australia/Sydney 2026-04-05 02:30): APScheduler 3.11.3
  + ZoneInfo fires CronTrigger twice (fold=0 at +11:00, fold=1 at +10:00), while naive DateTrigger
  defaults to fold=0 (+11:00) and fires once.
- APScheduler 3.11.3 upstream quirk: `CronTrigger` for 00:00-00:59 (e.g. `0 0 * * *`) on Sydney
  spring-forward day (2026-10-04) skips 2026-10-05 due to UTC +24h day-increment in
  `CronTrigger._increment_field_value`; non-zero hours and autumn transitions do not skip.
"""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional, Tuple
from unittest.mock import patch
from zoneinfo import ZoneInfo

import apscheduler.schedulers.base as aps_base
import httpx
from fastapi import FastAPI
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from backend.app import config, database
from backend.app.models import ScheduledTask
from backend.app.routers import tasks
from backend.app.services import wxbot as wxbot_service
from backend.app.services.scheduler import PortalScheduler
from backend.app.services.task_scheduler import (
    DEFAULT_TIMEZONE,
    TaskSchedulerService,
    build_trigger,
    job_id_for_task,
)
from scripts.myplan_watcher import cadence

SYDNEY = ZoneInfo("Australia/Sydney")
BOT_TOKEN = "test-scheduler-time-token"
AUTH_HEADER = {"Authorization": f"Bearer {BOT_TOKEN}"}


class DeterministicClock:
    """Controllable UTC clock for APScheduler and PortalScheduler tests."""

    def __init__(self, initial_utc: datetime) -> None:
        if initial_utc.tzinfo is None:
            raise ValueError("initial_utc must be timezone-aware")
        self._now_utc = initial_utc.astimezone(timezone.utc)

    def set(self, dt: datetime) -> None:
        self._now_utc = dt.astimezone(timezone.utc)

    def advance(self, **kwargs) -> datetime:
        self._now_utc += timedelta(**kwargs)
        return self._now_utc

    def now_utc(self) -> datetime:
        return self._now_utc

    def now(self, tz=None) -> datetime:
        if tz is None:
            return self._now_utc.replace(tzinfo=None)
        return self._now_utc.astimezone(tz)


def make_patched_datetime(clock: DeterministicClock):
    """Build a datetime subclass whose .now(tz) reads from DeterministicClock."""

    class _PatchedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.now(tz)

    return _PatchedDateTime


def to_utc_iso(iso_str: Optional[str]) -> str:
    if not iso_str:
        raise AssertionError("Expected non-empty ISO timestamp")
    return datetime.fromisoformat(iso_str).astimezone(timezone.utc).isoformat(timespec="seconds")


class _TaskSchedulerBaseTest(unittest.IsolatedAsyncioTestCase):
    """Shared isolated SQLite WAL + FastAPI + MockTransport harness (never imports main.py)."""

    initial_utc = datetime(2026, 6, 14, 22, 0, 0, tzinfo=timezone.utc)

    async def asyncSetUp(self):
        self.clock = DeterministicClock(self.initial_utc)
        self._dt_patch = patch.object(aps_base, "datetime", make_patched_datetime(self.clock))
        self._dt_patch.start()
        self.addCleanup(self._dt_patch.stop)

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db_path = Path(folder.name) / "scheduler_time.db"
        self.engine = create_engine(
            f"sqlite:///{self.db_path}",
            connect_args={"check_same_thread": False},
        )
        self.addCleanup(self.engine.dispose)
        event.listen(self.engine, "connect", database._set_sqlite_pragma)
        database.Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)

        settings = patch.multiple(
            config,
            WIN_BOT_URL="http://winbot.test:8765",
            BOT_API_TOKEN=BOT_TOKEN,
            BARK_BASE_URL="https://bark.test",
            BARK_DEVICE_KEY="fake-bark-device-key",
            BARK_SOUND="bell",
        )
        settings.start()
        self.addCleanup(settings.stop)

        self.wxbot_calls: List[dict] = []
        self.bark_calls: List[dict] = []
        self.http_handler = self._default_http_handler

        self.scheduler = self._new_scheduler()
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
        self.addAsyncCleanup(self.api.aclose)

    def _default_http_handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        if request.url.host == "winbot.test":
            self.wxbot_calls.append(body)
            return httpx.Response(202, json={"ok": True})
        if request.url.host == "bark.test":
            self.bark_calls.append(body)
            return httpx.Response(200, json={"code": 200})
        raise AssertionError(f"Unexpected outbound host: {request.url}")

    def _make_client(self, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: self.http_handler(req)),
            timeout=timeout,
        )

    def _new_scheduler(self) -> TaskSchedulerService:
        return TaskSchedulerService(
            session_factory=self.session,
            http_client_factory=self._make_client,
        )

    async def _step_and_deliver(
        self,
        task_id: int,
        trigger,
        start_utc: datetime,
        end_utc: datetime,
    ) -> List[Tuple[datetime, Optional[str]]]:
        """Deterministically step trigger fire times within [start_utc, end_utc] and execute task."""
        deliveries: List[Tuple[datetime, Optional[str]]] = []
        prev_fire: Optional[datetime] = None
        cursor = start_utc.astimezone(timezone.utc)
        limit = end_utc.astimezone(timezone.utc)

        while True:
            next_fire = trigger.get_next_fire_time(prev_fire, cursor)
            if next_fire is None:
                break
            fire_utc = next_fire.astimezone(timezone.utc)
            if fire_utc > limit:
                break
            self.clock.set(fire_utc)
            status = await self.scheduler.execute_task(task_id)
            deliveries.append((fire_utc, status))
            prev_fire = next_fire
            cursor = fire_utc
        return deliveries


class TaskLifecycleAndRecoveryTests(_TaskSchedulerBaseTest):
    async def test_create_update_delete_lifecycle_with_sydney_utc_verification(self):
        # 1. Create once task (naive Sydney winter time 2026-06-15 09:00+10 -> 2026-06-14T23:00:00Z)
        once_res = await self.api.post(
            "/api/tasks",
            headers=AUTH_HEADER,
            json={
                "trigger_type": "once",
                "run_at": "2026-06-15T09:00:00",
                "room_id": "room-once",
                "content": "悉尼冬令时一次性提醒",
            },
        )
        self.assertEqual(once_res.status_code, 201)
        once_body = once_res.json()
        once_id = once_body["id"]
        self.assertEqual(once_body["timezone"], DEFAULT_TIMEZONE)
        self.assertEqual(once_body["status"], "PENDING")
        self.assertEqual(to_utc_iso(once_body["next_run_time"]), "2026-06-14T23:00:00+00:00")

        # 2. Create cron task (09:00 Australia/Sydney)
        cron_res = await self.api.post(
            "/api/tasks",
            headers=AUTH_HEADER,
            json={
                "trigger_type": "cron",
                "run_at": "0 9 * * *",
                "timezone": "Australia/Sydney",
                "room_id": "room-cron",
                "content": "悉尼每日播报",
            },
        )
        self.assertEqual(cron_res.status_code, 201)
        cron_id = cron_res.json()["id"]
        self.assertEqual(to_utc_iso(cron_res.json()["next_run_time"]), "2026-06-14T23:00:00+00:00")
        self.assertEqual(len(self.scheduler._scheduler.get_jobs()), 2)

        # 3. Modify cron schedule via PUT -> 10:30 Sydney (2026-06-15T00:30:00Z), no duplicate job
        put_res = await self.api.put(
            f"/api/tasks/{cron_id}",
            headers=AUTH_HEADER,
            json={
                "trigger_type": "cron",
                "run_at": "30 10 * * *",
                "timezone": "Australia/Sydney",
                "content": "悉尼每日播报（已改期）",
            },
        )
        self.assertEqual(put_res.status_code, 200)
        self.assertEqual(to_utc_iso(put_res.json()["next_run_time"]), "2026-06-15T00:30:00+00:00")
        self.assertEqual(len(self.scheduler._scheduler.get_jobs()), 2)

        # 4. Modify timezone via PATCH -> Asia/Shanghai (10:30+08 -> 2026-06-15T02:30:00Z)
        patch_res = await self.api.patch(
            f"/api/tasks/{cron_id}",
            headers=AUTH_HEADER,
            json={"timezone": "Asia/Shanghai"},
        )
        self.assertEqual(patch_res.status_code, 200)
        self.assertEqual(patch_res.json()["timezone"], "Asia/Shanghai")
        self.assertEqual(to_utc_iso(patch_res.json()["next_run_time"]), "2026-06-15T02:30:00+00:00")

        # 5. Executed once task updated to a new run_at resets status to PENDING and re-registers
        self.assertEqual(await self.scheduler.execute_task(once_id), "SENT_WECHAT")
        self.scheduler.cancel_task(once_id)
        self.assertIsNone(self.scheduler.get_next_run_time(once_id))
        resched_res = await self.api.patch(
            f"/api/tasks/{once_id}",
            headers=AUTH_HEADER,
            json={"run_at": "2026-06-15T11:00:00"},
        )
        self.assertEqual(resched_res.status_code, 200)
        self.assertEqual(resched_res.json()["status"], "PENDING")
        self.assertEqual(to_utc_iso(resched_res.json()["next_run_time"]), "2026-06-15T01:00:00+00:00")

        # 6. Delete both tasks -> removed from APScheduler and SQLite, not restored on restart
        self.assertEqual((await self.api.delete(f"/api/tasks/{once_id}", headers=AUTH_HEADER)).status_code, 200)
        self.assertEqual((await self.api.delete(f"/api/tasks/{cron_id}", headers=AUTH_HEADER)).status_code, 200)
        self.assertEqual((await self.api.delete(f"/api/tasks/{cron_id}", headers=AUTH_HEADER)).status_code, 404)
        self.assertEqual(self.scheduler._scheduler.get_jobs(), [])
        self.assertIsNone(self.scheduler.get_next_run_time(once_id))
        self.assertIsNone(self.scheduler.get_next_run_time(cron_id))

        restarted = self._new_scheduler()
        self.addCleanup(restarted.shutdown)
        self.assertEqual(restarted.start(), 0)
        self.assertEqual(restarted._scheduler.get_jobs(), [])

    async def test_restart_recovery_filters_once_status_and_skips_invalid_rows(self):
        with self.session() as db:
            pending_once = ScheduledTask(
                trigger_type="once",
                run_at="2026-06-15T09:30:00",
                timezone="Australia/Sydney",
                room_id="r-pending",
                content="pending once",
                status="PENDING",
            )
            sent_once = ScheduledTask(
                trigger_type="once",
                run_at="2026-06-15T10:00:00",
                timezone="Australia/Sydney",
                room_id="r-sent",
                content="sent once",
                status="SENT_WECHAT",
            )
            disabled_once = ScheduledTask(
                trigger_type="once",
                run_at="2026-06-15T10:30:00",
                timezone="Australia/Sydney",
                room_id="r-disabled",
                content="disabled once",
                status="DISABLED",
            )
            pending_cron = ScheduledTask(
                trigger_type="cron",
                run_at="0 9 * * *",
                timezone="Australia/Sydney",
                room_id="r-cron-1",
                content="cron pending",
                status="PENDING",
            )
            sent_cron = ScheduledTask(
                trigger_type="cron",
                run_at="30 21 * * *",
                timezone="Australia/Sydney",
                room_id="r-cron-2",
                content="cron previously sent",
                status="SENT_WECHAT",
            )
            bad_cron = ScheduledTask(
                trigger_type="cron",
                run_at="not-a-valid-cron",
                timezone="Australia/Sydney",
                room_id="r-bad",
                content="corrupt cron",
                status="PENDING",
            )
            db.add_all([pending_once, sent_once, disabled_once, pending_cron, sent_cron, bad_cron])
            db.commit()
            ids = {
                "pending_once": pending_once.id,
                "sent_once": sent_once.id,
                "disabled_once": disabled_once.id,
                "pending_cron": pending_cron.id,
                "sent_cron": sent_cron.id,
                "bad_cron": bad_cron.id,
            }

        # Shut down original scheduler and simulate process restart with a fresh instance
        self.scheduler.shutdown()
        self.assertFalse(self.scheduler.is_running)

        restarted = self._new_scheduler()
        self.addCleanup(restarted.shutdown)
        restored = restarted.start()

        self.assertTrue(restarted.is_running)
        self.assertEqual(restored, 3)
        self.assertEqual(len(restarted._scheduler.get_jobs()), 3)
        self.assertEqual(
            to_utc_iso(restarted.get_next_run_time(ids["pending_once"])),
            "2026-06-14T23:30:00+00:00",
        )
        self.assertEqual(
            to_utc_iso(restarted.get_next_run_time(ids["pending_cron"])),
            "2026-06-14T23:00:00+00:00",
        )
        self.assertEqual(
            to_utc_iso(restarted.get_next_run_time(ids["sent_cron"])),
            "2026-06-15T11:30:00+00:00",
        )
        self.assertIsNone(restarted.get_next_run_time(ids["sent_once"]))
        self.assertIsNone(restarted.get_next_run_time(ids["disabled_once"]))
        self.assertIsNone(restarted.get_next_run_time(ids["bad_cron"]))

        # Executing a restored task delivers once and updates SQLite status
        status = await restarted.execute_task(ids["pending_once"])
        self.assertEqual(status, "SENT_WECHAT")
        self.assertEqual(len(self.wxbot_calls), 1)
        self.assertEqual(len(self.bark_calls), 0)

    async def test_duplicate_registration_is_idempotent_and_delivers_once(self):
        with self.session() as db:
            once_task = ScheduledTask(
                trigger_type="once",
                run_at="2026-06-15T09:00:00",
                timezone="Australia/Sydney",
                room_id="r-dup-once",
                content="once dup test",
                status="PENDING",
            )
            cron_task = ScheduledTask(
                trigger_type="cron",
                run_at="0 9 * * *",
                timezone="Australia/Sydney",
                room_id="r-dup-cron",
                content="cron dup test",
                status="PENDING",
            )
            db.add_all([once_task, cron_task])
            db.commit()
            db.refresh(once_task)
            db.refresh(cron_task)

        # Repeated register_task and restore_tasks must replace in-place, never duplicate jobs
        for _ in range(3):
            self.assertTrue(self.scheduler.register_task(once_task))
            self.assertTrue(self.scheduler.register_task(cron_task))
        self.assertEqual(self.scheduler.restore_tasks(), 2)
        self.assertEqual(self.scheduler.restore_tasks(), 2)

        jobs = self.scheduler._scheduler.get_jobs()
        self.assertEqual(
            sorted(j.id for j in jobs),
            sorted([job_id_for_task(once_task.id), job_id_for_task(cron_task.id)]),
        )

        # Deliver once task (202 Accepted) -> 1 WeChat call, 0 Bark fallback, cannot re-register
        status = await self.scheduler.execute_task(once_task.id)
        self.assertEqual(status, "SENT_WECHAT")
        self.assertEqual(len(self.wxbot_calls), 1)
        self.assertEqual(len(self.bark_calls), 0)

        with self.session() as db:
            refreshed = db.get(ScheduledTask, once_task.id)
            self.assertEqual(refreshed.status, "SENT_WECHAT")
            self.assertFalse(self.scheduler.register_task(refreshed))

    async def test_delivery_policy_202_503_timeout_and_fallback_disabled(self):
        with self.session() as db:
            t_202 = ScheduledTask(
                trigger_type="once",
                run_at="2026-06-15T09:00:00",
                timezone="Australia/Sydney",
                room_id="r-202",
                task_type="ai_prompt",
                content="accepted 202",
                fallback_bark=True,
                status="PENDING",
            )
            t_503_fb = ScheduledTask(
                trigger_type="once",
                run_at="2026-06-15T09:05:00",
                timezone="Australia/Sydney",
                room_id="r-503-fb",
                content="503 with fallback",
                fallback_bark=True,
                status="PENDING",
            )
            t_503_nofb = ScheduledTask(
                trigger_type="once",
                run_at="2026-06-15T09:10:00",
                timezone="Australia/Sydney",
                room_id="r-503-nofb",
                content="503 without fallback",
                fallback_bark=False,
                status="PENDING",
            )
            t_timeout = ScheduledTask(
                trigger_type="once",
                run_at="2026-06-15T09:15:00",
                timezone="Australia/Sydney",
                room_id="r-timeout",
                content="timeout with fallback",
                fallback_bark=True,
                status="PENDING",
            )
            db.add_all([t_202, t_503_fb, t_503_nofb, t_timeout])
            db.commit()
            ids = (t_202.id, t_503_fb.id, t_503_nofb.id, t_timeout.id)

        # 202 Accepted -> SENT_WECHAT, no Bark fallback
        self.assertEqual(await self.scheduler.execute_task(ids[0]), "SENT_WECHAT")
        self.assertEqual(len(self.wxbot_calls), 1)
        self.assertEqual(len(self.bark_calls), 0)

        # 503 with fallback_bark=True -> FALLBACK_BARK (1 WeChat + 1 Bark)
        def on_503(request: httpx.Request):
            body = json.loads(request.content) if request.content else {}
            if request.url.host == "winbot.test":
                self.wxbot_calls.append(body)
                return httpx.Response(503, json={"detail": "paused"})
            self.bark_calls.append(body)
            return httpx.Response(200, json={"code": 200})

        self.http_handler = on_503
        self.assertEqual(await self.scheduler.execute_task(ids[1]), "FALLBACK_BARK")
        self.assertEqual(len(self.wxbot_calls), 2)
        self.assertEqual(len(self.bark_calls), 1)

        # 503 with fallback_bark=False -> FAILED (1 WeChat + 0 additional Bark)
        self.assertEqual(await self.scheduler.execute_task(ids[2]), "FAILED")
        self.assertEqual(len(self.wxbot_calls), 3)
        self.assertEqual(len(self.bark_calls), 1)

        # Timeout with fallback_bark=True -> FALLBACK_BARK
        async def on_timeout(request: httpx.Request):
            body = json.loads(request.content) if request.content else {}
            if request.url.host == "winbot.test":
                self.wxbot_calls.append(body)
                await asyncio.Event().wait()
            self.bark_calls.append(body)
            return httpx.Response(200, json={"code": 200})

        self.http_handler = on_timeout
        with patch.object(wxbot_service, "WXBOT_TIMEOUT_SECONDS", 0.05):
            self.assertEqual(await self.scheduler.execute_task(ids[3]), "FALLBACK_BARK")
        self.assertEqual(len(self.wxbot_calls), 4)
        self.assertEqual(len(self.bark_calls), 2)


class SydneyDstAndCrossDayTests(_TaskSchedulerBaseTest):
    async def test_normal_dates_winter_aest_summer_aedt_and_daily_0900_across_dst(self):
        with self.session() as db:
            cron_task = ScheduledTask(
                trigger_type="cron",
                run_at="0 9 * * *",
                timezone="Australia/Sydney",
                room_id="r-daily",
                content="09:00 悉尼播报",
                status="PENDING",
            )
            db.add(cron_task)
            db.commit()
            task_id = cron_task.id

        trigger = build_trigger("cron", "0 9 * * *", "Australia/Sydney")

        # Normal winter date (AEST +10:00): 2026-06-15 09:00+10 == 2026-06-14T23:00:00Z
        winter_runs = await self._step_and_deliver(
            task_id,
            trigger,
            datetime(2026, 6, 14, 22, 0, tzinfo=timezone.utc),
            datetime(2026, 6, 16, 0, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(
            [dt.isoformat(timespec="seconds") for dt, _ in winter_runs],
            ["2026-06-14T23:00:00+00:00", "2026-06-15T23:00:00+00:00"],
        )

        # Normal summer date (AEDT +11:00): 2026-12-15 09:00+11 == 2026-12-14T22:00:00Z
        summer_runs = await self._step_and_deliver(
            task_id,
            trigger,
            datetime(2026, 12, 14, 21, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 15, 23, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(
            [dt.isoformat(timespec="seconds") for dt, _ in summer_runs],
            ["2026-12-14T22:00:00+00:00", "2026-12-15T22:00:00+00:00"],
        )

        # Across Spring DST (2026-10-03 -> 2026-10-05): UTC shifts 23:00Z -> 22:00Z (23h, then 24h)
        spring_runs = await self._step_and_deliver(
            task_id,
            trigger,
            datetime(2026, 10, 2, 22, 0, tzinfo=timezone.utc),
            datetime(2026, 10, 4, 23, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(
            [dt.isoformat(timespec="seconds") for dt, _ in spring_runs],
            [
                "2026-10-02T23:00:00+00:00",
                "2026-10-03T22:00:00+00:00",
                "2026-10-04T22:00:00+00:00",
            ],
        )
        self.assertEqual((spring_runs[1][0] - spring_runs[0][0]).total_seconds(), 23 * 3600)
        self.assertEqual((spring_runs[2][0] - spring_runs[1][0]).total_seconds(), 24 * 3600)

        # Across Autumn DST (2026-04-04 -> 2026-04-06): UTC shifts 22:00Z -> 23:00Z (25h, then 24h)
        autumn_runs = await self._step_and_deliver(
            task_id,
            trigger,
            datetime(2026, 4, 3, 21, 0, tzinfo=timezone.utc),
            datetime(2026, 4, 6, 0, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(
            [dt.isoformat(timespec="seconds") for dt, _ in autumn_runs],
            [
                "2026-04-03T22:00:00+00:00",
                "2026-04-04T23:00:00+00:00",
                "2026-04-05T23:00:00+00:00",
            ],
        )
        self.assertEqual((autumn_runs[1][0] - autumn_runs[0][0]).total_seconds(), 25 * 3600)
        self.assertEqual((autumn_runs[2][0] - autumn_runs[1][0]).total_seconds(), 24 * 3600)
        self.assertEqual(len(self.wxbot_calls), 10)

    async def test_spring_forward_nonexistent_local_time_0230_sydney(self):
        # 2026-10-04: Australia/Sydney jumps 02:00+10:00 -> 03:00+11:00 (02:00-02:59 nonexistent)
        self.clock.set(datetime(2026, 10, 3, 15, 30, 0, tzinfo=timezone.utc))  # 01:30+10 Sydney

        cron_res = await self.api.post(
            "/api/tasks",
            headers=AUTH_HEADER,
            json={
                "trigger_type": "cron",
                "run_at": "30 2 * * *",
                "timezone": "Australia/Sydney",
                "room_id": "r-spring-cron",
                "content": "春季不存在本地时间 cron",
            },
        )
        self.assertEqual(cron_res.status_code, 201)
        cron_id = cron_res.json()["id"]
        # PEP 495 + APScheduler resolves nonexistent 02:30+10 -> 2026-10-03T16:30:00Z (03:30+11)
        self.assertEqual(to_utc_iso(cron_res.json()["next_run_time"]), "2026-10-03T16:30:00+00:00")

        cron_trigger = build_trigger("cron", "30 2 * * *", "Australia/Sydney")
        cron_runs = await self._step_and_deliver(
            cron_id,
            cron_trigger,
            datetime(2026, 10, 3, 15, 30, tzinfo=timezone.utc),
            datetime(2026, 10, 4, 16, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(
            [dt.isoformat(timespec="seconds") for dt, _ in cron_runs],
            [
                "2026-10-03T16:30:00+00:00",  # 2026-10-04 03:30+11 (shifted +1h)
                "2026-10-04T15:30:00+00:00",  # 2026-10-05 02:30+11 (23h later)
            ],
        )
        self.assertEqual((cron_runs[1][0] - cron_runs[0][0]).total_seconds(), 23 * 3600)

        # Naive once task at nonexistent 2026-10-04T02:30:00 -> fires once at 16:30Z
        self.clock.set(datetime(2026, 10, 3, 15, 30, 0, tzinfo=timezone.utc))
        once_res = await self.api.post(
            "/api/tasks",
            headers=AUTH_HEADER,
            json={
                "trigger_type": "once",
                "run_at": "2026-10-04T02:30:00",
                "timezone": "Australia/Sydney",
                "room_id": "r-spring-once",
                "content": "春季不存在本地时间 once",
            },
        )
        self.assertEqual(once_res.status_code, 201)
        once_id = once_res.json()["id"]
        self.assertEqual(to_utc_iso(once_res.json()["next_run_time"]), "2026-10-03T16:30:00+00:00")

        once_trigger = build_trigger("once", "2026-10-04T02:30:00", "Australia/Sydney")
        once_runs = await self._step_and_deliver(
            once_id,
            once_trigger,
            datetime(2026, 10, 3, 15, 30, tzinfo=timezone.utc),
            datetime(2026, 10, 4, 16, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(
            [dt.isoformat(timespec="seconds") for dt, _ in once_runs],
            ["2026-10-03T16:30:00+00:00"],
        )
        self.assertEqual(len(self.wxbot_calls), 3)

    async def test_autumn_fallback_repeated_local_time_0230_sydney(self):
        # 2026-04-05: Australia/Sydney falls back 03:00+11:00 -> 02:00+10:00 (02:00-02:59 repeats)
        self.clock.set(datetime(2026, 4, 4, 14, 30, 0, tzinfo=timezone.utc))  # 01:30+11 Sydney

        cron_res = await self.api.post(
            "/api/tasks",
            headers=AUTH_HEADER,
            json={
                "trigger_type": "cron",
                "run_at": "30 2 * * *",
                "timezone": "Australia/Sydney",
                "room_id": "r-autumn-cron",
                "content": "秋季重复本地时间 cron",
            },
        )
        self.assertEqual(cron_res.status_code, 201)
        cron_id = cron_res.json()["id"]
        # First occurrence is fold=0 (+11:00 -> 15:30Z)
        self.assertEqual(to_utc_iso(cron_res.json()["next_run_time"]), "2026-04-04T15:30:00+00:00")

        # APScheduler 3.11.3 fires CronTrigger twice during the repeated hour (15:30Z and 16:30Z),
        # then advances 24h to 2026-04-06 02:30+10 (2026-04-05T16:30:00Z).
        cron_trigger = build_trigger("cron", "30 2 * * *", "Australia/Sydney")
        cron_runs = await self._step_and_deliver(
            cron_id,
            cron_trigger,
            datetime(2026, 4, 4, 14, 30, tzinfo=timezone.utc),
            datetime(2026, 4, 5, 17, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(
            [dt.isoformat(timespec="seconds") for dt, _ in cron_runs],
            [
                "2026-04-04T15:30:00+00:00",  # 2026-04-05 02:30+11 (fold=0)
                "2026-04-04T16:30:00+00:00",  # 2026-04-05 02:30+10 (fold=1)
                "2026-04-05T16:30:00+00:00",  # 2026-04-06 02:30+10 (24h after fold=1)
            ],
        )

        # Naive once task defaults to fold=0 (+11:00 -> 15:30Z) and delivers once
        self.clock.set(datetime(2026, 4, 4, 14, 30, 0, tzinfo=timezone.utc))
        once_naive = await self.api.post(
            "/api/tasks",
            headers=AUTH_HEADER,
            json={
                "trigger_type": "once",
                "run_at": "2026-04-05T02:30:00",
                "timezone": "Australia/Sydney",
                "room_id": "r-autumn-once-naive",
                "content": "秋季重复时间 naive once",
            },
        )
        self.assertEqual(once_naive.status_code, 201)
        self.assertEqual(to_utc_iso(once_naive.json()["next_run_time"]), "2026-04-04T15:30:00+00:00")

        # Explicit offsets distinguish fold=0 (+11:00) vs fold=1 (+10:00)
        once_fold0 = await self.api.post(
            "/api/tasks",
            headers=AUTH_HEADER,
            json={
                "trigger_type": "once",
                "run_at": "2026-04-05T02:30:00+11:00",
                "timezone": "Australia/Sydney",
                "room_id": "r-autumn-fold0",
                "content": "秋季 +11:00",
            },
        )
        once_fold1 = await self.api.post(
            "/api/tasks",
            headers=AUTH_HEADER,
            json={
                "trigger_type": "once",
                "run_at": "2026-04-05T02:30:00+10:00",
                "timezone": "Australia/Sydney",
                "room_id": "r-autumn-fold1",
                "content": "秋季 +10:00",
            },
        )
        self.assertEqual(once_fold0.status_code, 201)
        self.assertEqual(once_fold1.status_code, 201)
        self.assertEqual(to_utc_iso(once_fold0.json()["next_run_time"]), "2026-04-04T15:30:00+00:00")
        self.assertEqual(to_utc_iso(once_fold1.json()["next_run_time"]), "2026-04-04T16:30:00+00:00")

        # Deliver naive once -> exactly 1 delivery
        naive_runs = await self._step_and_deliver(
            once_naive.json()["id"],
            build_trigger("once", "2026-04-05T02:30:00", "Australia/Sydney"),
            datetime(2026, 4, 4, 14, 30, tzinfo=timezone.utc),
            datetime(2026, 4, 4, 18, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(
            [dt.isoformat(timespec="seconds") for dt, _ in naive_runs],
            ["2026-04-04T15:30:00+00:00"],
        )
        self.assertEqual(len(self.wxbot_calls), 4)

    async def test_cross_day_midnight_utc_divergence_and_dst_transitions(self):
        with self.session() as db:
            t_mid = ScheduledTask(
                trigger_type="cron",
                run_at="0 0 * * *",
                timezone="Australia/Sydney",
                room_id="r-mid",
                content="悉尼零点跨日",
                status="PENDING",
            )
            t_late = ScheduledTask(
                trigger_type="cron",
                run_at="59 23 * * *",
                timezone="Australia/Sydney",
                room_id="r-late",
                content="悉尼 23:59 跨日",
                status="PENDING",
            )
            db.add_all([t_mid, t_late])
            db.commit()
            mid_id, late_id = t_mid.id, t_late.id

        # 1. Normal winter cross-day: 2026-06-15T13:30Z == 2026-06-15T23:30+10 Sydney
        #    Midnight in Sydney (2026-06-16 00:00+10) occurs on UTC date 2026-06-15T14:00:00Z
        mid_trigger = build_trigger("cron", "0 0 * * *", "Australia/Sydney")
        normal_mid = await self._step_and_deliver(
            mid_id,
            mid_trigger,
            datetime(2026, 6, 15, 13, 30, tzinfo=timezone.utc),
            datetime(2026, 6, 16, 15, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(
            [dt.isoformat(timespec="seconds") for dt, _ in normal_mid],
            ["2026-06-15T14:00:00+00:00", "2026-06-16T14:00:00+00:00"],
        )

        # 2. Autumn DST cross-day (2026-04-05 -> 2026-04-06): 25h UTC interval
        autumn_mid = await self._step_and_deliver(
            mid_id,
            mid_trigger,
            datetime(2026, 4, 4, 12, 30, tzinfo=timezone.utc),
            datetime(2026, 4, 5, 15, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(
            [dt.isoformat(timespec="seconds") for dt, _ in autumn_mid],
            ["2026-04-04T13:00:00+00:00", "2026-04-05T14:00:00+00:00"],
        )
        self.assertEqual((autumn_mid[1][0] - autumn_mid[0][0]).total_seconds(), 25 * 3600)

        # 3. Spring DST cross-day with 23:59 (2026-10-03 -> 2026-10-05): 23h then 24h UTC interval
        late_trigger = build_trigger("cron", "59 23 * * *", "Australia/Sydney")
        spring_late = await self._step_and_deliver(
            late_id,
            late_trigger,
            datetime(2026, 10, 3, 13, 0, tzinfo=timezone.utc),
            datetime(2026, 10, 5, 14, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(
            [dt.isoformat(timespec="seconds") for dt, _ in spring_late],
            [
                "2026-10-03T13:59:00+00:00",
                "2026-10-04T12:59:00+00:00",
                "2026-10-05T12:59:00+00:00",
            ],
        )
        self.assertEqual((spring_late[1][0] - spring_late[0][0]).total_seconds(), 23 * 3600)
        self.assertEqual((spring_late[2][0] - spring_late[1][0]).total_seconds(), 24 * 3600)
        self.assertEqual(len(self.wxbot_calls), 7)


class PortalSchedulerAndCadenceTests(unittest.IsolatedAsyncioTestCase):
    """Tests for PortalScheduler (mocked systemd) + myplan_watcher Sydney cadence windows."""

    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp_path = Path(folder.name)
        self.windows_db = self.tmp_path / "windows.db"
        self.state_file = self.tmp_path / "state.json"

        patches = patch.multiple(
            cadence,
            DATA_DIR=self.tmp_path,
            DB=self.windows_db,
            STATE_FILE=self.state_file,
        )
        patches.start()
        self.addCleanup(patches.stop)

    async def test_disabled_window_blocks_trigger_and_reenable_triggers_once(self):
        # 2026-10-02T14:30:00Z == 2026-10-03T00:30:00+10:00 (already Oct 3 in Sydney, Oct 2 in UTC)
        clock = DeterministicClock(datetime(2026, 10, 2, 14, 30, 0, tzinfo=timezone.utc))
        triggered: List[str] = []

        with cadence.connect() as db:
            db.execute("UPDATE windows SET enabled = 0")
            db.execute(
                "INSERT INTO windows(term, start, end, enabled) VALUES ('TEST_WIN', '2026-10-03', '2026-10-05', 0)"
            )
            cadence.set_interval_minutes(60, db)

        scheduler = PortalScheduler(
            trigger_fn=lambda unit: (triggered.append(unit) or True, "triggered"),
            clock=clock.now_utc,
        )
        scheduler.register(
            name="cwam",
            unit="myplan-watcher.service",
            compute_next_run=lambda now: cadence.next_run_at(now=now, state_path=self.state_file),
            in_flight_grace_sec=90,
        )
        scheduler.start()
        try:
            await asyncio.sleep(0.05)
            self.assertEqual(triggered, [])
            self.assertIsNone(scheduler.get_job_status("cwam")["next_run_at"])

            # Enable window -> Sydney date 2026-10-03 matches even though UTC date is 2026-10-02
            with cadence.connect() as db:
                db.execute("UPDATE windows SET enabled = 1 WHERE term = 'TEST_WIN'")
            scheduler.reschedule("cwam")
            await asyncio.sleep(0.05)
            self.assertEqual(triggered, ["myplan-watcher.service"])
        finally:
            await scheduler.stop()
        self.assertFalse(scheduler._running)
        self.assertIsNone(scheduler._task)

    async def test_duplicate_register_replaces_job_and_start_is_idempotent(self):
        clock = DeterministicClock(datetime(2026, 6, 15, 0, 0, 0, tzinfo=timezone.utc))
        triggered: List[str] = []

        scheduler = PortalScheduler(
            trigger_fn=lambda unit: (triggered.append(unit) or True, "triggered"),
            clock=clock.now_utc,
        )
        scheduler.register("cwam", "old-unit.service", lambda now: now)
        scheduler.register("cwam", "new-unit.service", lambda now: now, in_flight_grace_sec=90)
        self.assertEqual(list(scheduler._jobs.keys()), ["cwam"])

        scheduler.start()
        first_task = scheduler._task
        scheduler.start()  # idempotent second start
        self.assertIs(scheduler._task, first_task)
        try:
            await asyncio.sleep(0.05)
            self.assertEqual(triggered, ["new-unit.service"])
        finally:
            await scheduler.stop()
        self.assertIsNone(scheduler._task)

    async def test_cadence_sydney_dst_spring_autumn_and_cross_day_window_end(self):
        with cadence.connect() as db:
            db.execute("UPDATE windows SET enabled = 0")
            db.execute(
                "INSERT INTO windows(term, start, end, enabled) VALUES ('SPRING', '2026-10-03', '2026-10-05', 1)"
            )
            db.execute(
                "INSERT INTO windows(term, start, end, enabled) VALUES ('AUTUMN', '2026-04-04', '2026-04-06', 1)"
            )
            cadence.set_interval_minutes(60, db)

        # Spring forward: 2026-10-04 01:30+10 (15:30Z) + 60m -> 16:30Z (03:30+11)
        nxt_spring = cadence.next_run_at(
            now=datetime(2026, 10, 4, 1, 45, tzinfo=SYDNEY),
            state_path=self.state_file,
            last_run_override=datetime(2026, 10, 4, 1, 30, tzinfo=SYDNEY),
        )
        self.assertEqual(
            nxt_spring.astimezone(timezone.utc).isoformat(timespec="seconds"),
            "2026-10-03T16:30:00+00:00",
        )

        # Autumn fall back: 01:30+11 (14:30Z) + 60m -> 02:30+11 (15:30Z); next wall-clock +60m -> 03:30+10 (17:30Z)
        aut1 = cadence.next_run_at(
            now=datetime(2026, 4, 5, 1, 45, tzinfo=SYDNEY),
            state_path=self.state_file,
            last_run_override=datetime(2026, 4, 5, 1, 30, tzinfo=SYDNEY),
        )
        self.assertEqual(
            aut1.astimezone(timezone.utc).isoformat(timespec="seconds"),
            "2026-04-04T15:30:00+00:00",
        )
        aut2 = cadence.next_run_at(
            now=aut1,
            state_path=self.state_file,
            last_run_override=aut1,
        )
        self.assertEqual(
            aut2.astimezone(timezone.utc).isoformat(timespec="seconds"),
            "2026-04-04T17:30:00+00:00",
        )

        # Cross-day past window end: 2026-10-05 23:30+11 + 60m -> 2026-10-06 00:30+11 (outside window -> None)
        past_end = cadence.next_run_at(
            now=datetime(2026, 10, 5, 23, 45, tzinfo=SYDNEY),
            state_path=self.state_file,
            last_run_override=datetime(2026, 10, 5, 23, 30, tzinfo=SYDNEY),
        )
        self.assertIsNone(past_end)


if __name__ == "__main__":
    unittest.main()
