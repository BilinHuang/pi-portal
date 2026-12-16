"""Offline regression tests for Notification Hub, Scheduled Tasks/WxBot, and CI standalone Bark.

Covers gaps beyond test_notify.py, test_wxbot.py, test_tasks.py, and test_pipeline_notify.py:
1. Notification Hub: partial success with business rejection/timeout/unknown/unconfigured
   channels, fake-clock cooldown boundaries, post-restart deduplication, and secret redaction.
2. Scheduled Tasks & WxBot: HTTP 202 accepted without duplicate Bark fallback, exact fallback
   counts across failure modes and fallback_bark=False, Bark fallback failures, restart task
   dedup, Sydney DST cron transitions, path isolation from Hub logs, and secret redaction.
3. CI Standalone Bark (scripts/pipeline_notify.py): end-to-end HTTPSConnection doubles for
   custom paths, business rejection, HTTP errors, redirects, malformed JSON, timeouts, unsafe
   base URLs, and secret redaction.
"""
from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
import logging
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import httpx
from fastapi import FastAPI
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from backend.app import config, database
from backend.app.models import NotificationLog, ScheduledTask
from backend.app.routers import notify, tasks, wxbot
from backend.app.services import task_scheduler as task_scheduler_module
from backend.app.services import wxbot as wxbot_service
from backend.app.services.notify import hub
from backend.app.services.task_scheduler import TaskSchedulerService, build_trigger, job_id_for_task
from scripts import pipeline_notify


HUB_ROOT = "/api/v1/notify"
FAKE_HUB_KEY = "SENTINEL_HUB_API_KEY_901"
FAKE_BARK_KEY = "SENTINEL_BARK_DEVICE_KEY_902"
FAKE_WXPUSHER_TOKEN = "SENTINEL_WXPUSHER_APP_TOKEN_903"
FAKE_WECOM_SECRET = "SENTINEL_WECOM_CORP_SECRET_904"
FAKE_RELAY_TOKEN = "SENTINEL_RELAY_BEARER_TOKEN_905"
FAKE_BOT_TOKEN = "SENTINEL_WXBOT_API_TOKEN_906"
FAKE_CI_BARK_KEY = "SENTINEL_CI_BARK_DEVICE_KEY_907"

ALL_FAKE_SECRETS = (
    FAKE_HUB_KEY,
    FAKE_BARK_KEY,
    FAKE_WXPUSHER_TOKEN,
    FAKE_WECOM_SECRET,
    FAKE_RELAY_TOKEN,
    FAKE_BOT_TOKEN,
    FAKE_CI_BARK_KEY,
)

BASE_MESSAGE = {
    "source": "regression-suite",
    "title": "回归测试告警",
    "body": "离线验证多通道与回退行为",
}


class FakeClock:
    """Deterministic UTC clock for testing cooldown boundaries and restarts."""

    def __init__(self, start: datetime) -> None:
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def advance(self, **kwargs) -> datetime:
        self.current += timedelta(**kwargs)
        return self.current


class _ListLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(self.format(record))

    def combined(self) -> str:
        return "\n".join(self.messages)


class NotificationHubRegressionTests(unittest.IsolatedAsyncioTestCase):
    """Path 1: Notification Hub (/api/v1/notify) regression coverage."""

    async def asyncSetUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "hub_regression.db"
        self.clock = FakeClock(datetime(2026, 12, 17, 0, 0, 0, tzinfo=timezone.utc))

        def stamp_created_at(_mapper, _connection, target: NotificationLog) -> None:
            target.created_at = self.clock()

        event.listen(NotificationLog, "before_insert", stamp_created_at)
        self.addCleanup(event.remove, NotificationLog, "before_insert", stamp_created_at)

        clock_patch = patch.object(hub, "utc_now", side_effect=self.clock)
        clock_patch.start()
        self.addCleanup(clock_patch.stop)

        settings = patch.multiple(
            config,
            DATA_DIR=self.db_path.parent,
            NOTIFY_API_KEY=FAKE_HUB_KEY,
            NOTIFY_ROUTES={
                "info": ["wxpusher"],
                "warning": ["wxpusher"],
                "critical": ["wxpusher", "bark"],
            },
            WXPUSHER_APP_TOKEN=FAKE_WXPUSHER_TOKEN,
            WXPUSHER_UID="UID_regression_test",
            WECOM_API_BASE_URL="https://wecom.test",
            WECOM_CORP_ID="corp_test",
            WECOM_CORP_SECRET=FAKE_WECOM_SECRET,
            WECOM_AGENT_ID="100001",
            WECOM_TO_USER="user_test",
            BARK_BASE_URL="https://bark.test",
            BARK_DEVICE_KEY=FAKE_BARK_KEY,
            BARK_SOUND="bell",
            WIN_WX_RELAY_URL="http://relay.test/notify",
            WIN_WX_RELAY_TOKEN=FAKE_RELAY_TOKEN,
        )
        settings.start()
        self.addCleanup(settings.stop)

        self.calls: Counter[str] = Counter()
        self.engine = None
        self.session = None
        self.app = None
        self.api = None
        self._build_app(self._default_success)

    async def asyncTearDown(self) -> None:
        await self._close_app()

    def _build_app(self, http_handler) -> None:
        self.engine = create_engine(
            f"sqlite:///{self.db_path}",
            connect_args={"check_same_thread": False},
        )
        event.listen(self.engine, "connect", database._set_sqlite_pragma)
        database.Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)

        def test_db():
            with self.session() as db:
                yield db

        self.app = FastAPI()
        self.app.include_router(notify.router)
        self.app.dependency_overrides[database.get_db] = test_db
        self._mock_http(http_handler)
        self.api = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://hub.test",
        )

    async def _close_app(self) -> None:
        if self.api is not None:
            await self.api.aclose()
            self.api = None
        if self.engine is not None:
            self.engine.dispose()
            self.engine = None

    def _mock_http(self, handler) -> None:
        async def get_client():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                yield client

        self.app.dependency_overrides[notify.get_http_client] = get_client

    def _default_success(self, request: httpx.Request) -> httpx.Response:
        self.calls[request.url.host] += 1
        if request.url.host == "wxpusher.zjiecode.com":
            return httpx.Response(200, json={"code": 1000, "data": [{"code": 1000}]})
        if request.url.host == "wecom.test":
            if request.method == "GET":
                return httpx.Response(200, json={"errcode": 0, "access_token": "tok_test"})
            return httpx.Response(200, json={"errcode": 0})
        return httpx.Response(200, json={"code": 200})

    async def _send(self, **overrides) -> httpx.Response:
        return await self.api.post(
            HUB_ROOT,
            headers={"X-Notify-Key": FAKE_HUB_KEY},
            json={**BASE_MESSAGE, **overrides},
        )

    def _assert_no_secrets(self, text: str) -> None:
        for secret in ALL_FAKE_SECRETS:
            self.assertNotIn(secret, text)

    async def test_partial_success_with_business_rejection_timeout_and_unknown_channel(self) -> None:
        async def mixed_handler(request: httpx.Request) -> httpx.Response:
            host = request.url.host
            self.calls[host] += 1
            if host == "bark.test":
                return httpx.Response(
                    200,
                    json={"code": 400, "message": f"invalid device_key {FAKE_BARK_KEY}"},
                )
            if host == "wxpusher.zjiecode.com":
                await asyncio.Event().wait()
            if host == "relay.test":
                return httpx.Response(200, json={"ok": True})
            raise AssertionError(f"Unexpected host: {host}")

        self._mock_http(mixed_handler)
        with patch.object(hub, "ATTEMPT_TIMEOUT", 0.05):
            response = await self._send(
                level="critical",
                channels=["bark", "wxpusher", "win_wx_relay", "nonexistent_channel"],
            )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["status"], "partial")
        self.assertIsNone(body["error"])
        self.assertEqual(
            body["delivery_results"],
            {
                "bark": {"status": "failed", "attempts": 2, "reason": "provider_code_400"},
                "wxpusher": {"status": "failed", "attempts": 2, "reason": "timeout"},
                "win_wx_relay": {"status": "sent", "attempts": 1, "reason": None},
                "nonexistent_channel": {"status": "failed", "attempts": 0, "reason": "unknown_channel"},
            },
        )
        self.assertEqual(
            self.calls,
            Counter({"bark.test": 2, "wxpusher.zjiecode.com": 2, "relay.test": 1}),
        )
        self._assert_no_secrets(response.text)

        logs_response = await self.api.get(f"{HUB_ROOT}/logs", headers={"X-Notify-Key": FAKE_HUB_KEY})
        self.assertEqual(logs_response.status_code, 200)
        self._assert_no_secrets(logs_response.text)

    async def test_explicit_unconfigured_channel_is_partial_while_default_route_is_sent(self) -> None:
        with patch.object(config, "WECOM_CORP_SECRET", ""), patch.object(
            config, "NOTIFY_ROUTES", {"critical": ["wecom", "bark"]}
        ):
            default_resp = await self._send(level="critical")
            explicit_resp = await self._send(level="critical", channels=["wecom", "bark"])

        self.assertEqual(default_resp.status_code, 200)
        self.assertEqual(default_resp.json()["status"], "sent")
        self.assertEqual(
            default_resp.json()["delivery_results"]["wecom"],
            {"status": "skipped", "attempts": 0, "reason": "not_configured"},
        )

        self.assertEqual(explicit_resp.status_code, 200)
        self.assertEqual(explicit_resp.json()["status"], "partial")
        self.assertEqual(
            explicit_resp.json()["delivery_results"],
            {
                "wecom": {"status": "skipped", "attempts": 0, "reason": "not_configured"},
                "bark": {"status": "sent", "attempts": 1, "reason": None},
            },
        )
        self.assertEqual(self.calls, Counter({"bark.test": 2}))

    async def test_cooldown_window_exact_boundaries_and_cross_source_with_fake_clock(self) -> None:
        # T + 0.0s: initial delivery succeeds
        r1 = await self._send(source="script-a", channels=["bark"], dedup_key="boundary:key", cooldown_sec=60)
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json()["status"], "sent")
        self.assertEqual(self.calls["bark.test"], 1)

        # T + 59.9s: still strictly inside 60s window -> suppressed even from a different source
        self.clock.advance(seconds=59, microseconds=900_000)
        r2 = await self._send(source="script-b", channels=["bark"], dedup_key="boundary:key", cooldown_sec=60)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["status"], "suppressed")
        self.assertEqual(
            r2.json()["delivery_results"],
            {"bark": {"status": "suppressed", "attempts": 0, "reason": "cooldown"}},
        )
        self.assertEqual(self.calls["bark.test"], 1)

        # T + 60.0s: exact boundary (age == cooldown_sec) -> cooldown expired, sends again
        self.clock.advance(microseconds=100_000)
        r3 = await self._send(source="script-a", channels=["bark"], dedup_key="boundary:key", cooldown_sec=60)
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.json()["status"], "sent")
        self.assertEqual(self.calls["bark.test"], 2)

        # cooldown_sec=0 never suppresses even at the exact same timestamp
        r4 = await self._send(source="script-a", channels=["bark"], dedup_key="boundary:key", cooldown_sec=0)
        self.assertEqual(r4.status_code, 200)
        self.assertEqual(r4.json()["status"], "sent")
        self.assertEqual(self.calls["bark.test"], 3)

    async def test_post_restart_deduplication_persists_across_new_app_and_engine(self) -> None:
        # Before restart: partial delivery starts cooldown; failed delivery does not
        def before_restart_handler(request: httpx.Request) -> httpx.Response:
            self.calls[request.url.host] += 1
            if request.url.host == "bark.test":
                return httpx.Response(200, json={"code": 200})
            return httpx.Response(503, json={"detail": "down"})

        self._mock_http(before_restart_handler)
        partial_resp = await self._send(
            channels=["bark", "win_wx_relay"],
            dedup_key="restart:partial",
            cooldown_sec=120,
        )
        self.assertEqual(partial_resp.status_code, 200)
        self.assertEqual(partial_resp.json()["status"], "partial")

        failed_resp = await self._send(
            channels=["win_wx_relay"],
            dedup_key="restart:failed",
            cooldown_sec=120,
        )
        self.assertEqual(failed_resp.status_code, 502)
        self.assertEqual(failed_resp.json()["status"], "failed")
        self.assertEqual(self.calls, Counter({"bark.test": 1, "relay.test": 4}))

        # Simulate process restart: dispose engine, rebuild FastAPI app & sessionmaker on same SQLite DB
        await self._close_app()
        self.calls.clear()
        self._build_app(self._default_success)

        # At T + 119s: restart:partial must still be suppressed; restart:failed must deliver
        self.clock.advance(seconds=119)
        suppressed_after_restart = await self._send(
            channels=["bark", "win_wx_relay"],
            dedup_key="restart:partial",
            cooldown_sec=120,
        )
        self.assertEqual(suppressed_after_restart.status_code, 200)
        self.assertEqual(suppressed_after_restart.json()["status"], "suppressed")
        self.assertEqual(self.calls, Counter())

        retried_failed_after_restart = await self._send(
            channels=["win_wx_relay"],
            dedup_key="restart:failed",
            cooldown_sec=120,
        )
        self.assertEqual(retried_failed_after_restart.status_code, 200)
        self.assertEqual(retried_failed_after_restart.json()["status"], "sent")
        self.assertEqual(self.calls, Counter({"relay.test": 1}))

        # At T + 120s: restart:partial window expires -> delivers again
        self.clock.advance(seconds=1)
        sent_after_window = await self._send(
            channels=["bark"],
            dedup_key="restart:partial",
            cooldown_sec=120,
        )
        self.assertEqual(sent_after_window.status_code, 200)
        self.assertEqual(sent_after_window.json()["status"], "sent")
        self.assertEqual(self.calls["bark.test"], 1)

    async def test_unexpected_exception_and_upstream_errors_redact_all_secrets(self) -> None:
        def leaky_handler(request: httpx.Request) -> httpx.Response:
            host = request.url.host
            self.calls[host] += 1
            if host == "relay.test":
                raise RuntimeError(f"unexpected crash leaking {FAKE_RELAY_TOKEN}")
            if host == "bark.test":
                return httpx.Response(500, text=f"server error {FAKE_BARK_KEY}")
            if host == "wxpusher.zjiecode.com":
                return httpx.Response(
                    200,
                    json={"code": 1000, "data": [{"code": 1001, "status": f"denied {FAKE_WXPUSHER_TOKEN}"}]},
                )
            if host == "wecom.test":
                return httpx.Response(
                    200,
                    json={"errcode": 40013, "errmsg": f"invalid secret {FAKE_WECOM_SECRET}"},
                )
            raise AssertionError(f"Unexpected host: {host}")

        self._mock_http(leaky_handler)
        log_handler = _ListLogHandler()
        root_logger = logging.getLogger()
        root_logger.addHandler(log_handler)
        self.addCleanup(root_logger.removeHandler, log_handler)

        response = await self._send(channels=["bark", "wxpusher", "wecom", "win_wx_relay"])
        self.assertEqual(response.status_code, 502)
        payload = response.json()
        self.assertEqual(payload["status"], "failed")
        self.assertEqual(payload["error"], "all_deliveries_failed")
        self.assertEqual(
            payload["delivery_results"],
            {
                "bark": {"status": "failed", "attempts": 2, "reason": "http_500"},
                "wxpusher": {"status": "failed", "attempts": 2, "reason": "recipient_rejected"},
                "wecom": {"status": "failed", "attempts": 2, "reason": "provider_code_40013"},
                "win_wx_relay": {"status": "failed", "attempts": 2, "reason": "provider_error"},
            },
        )
        self.assertEqual(
            self.calls,
            Counter({"bark.test": 2, "wxpusher.zjiecode.com": 2, "wecom.test": 2, "relay.test": 2}),
        )

        # Verify zero secret leakage across API response, /logs endpoint, SQLite rows, and Python logs
        self._assert_no_secrets(response.text)
        logs_resp = await self.api.get(f"{HUB_ROOT}/logs", headers={"X-Notify-Key": FAKE_HUB_KEY})
        self.assertEqual(logs_resp.status_code, 200)
        self._assert_no_secrets(logs_resp.text)
        with sqlite3.connect(self.db_path) as conn:
            raw_rows = str(conn.execute("SELECT * FROM notification_logs").fetchall())
        self._assert_no_secrets(raw_rows)
        self._assert_no_secrets(log_handler.combined())


class ScheduledTaskAndWxBotRegressionTests(unittest.IsolatedAsyncioTestCase):
    """Path 2: Scheduled Tasks (/api/tasks, TaskSchedulerService) and WxBot (/api/wxbot)."""

    async def asyncSetUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "tasks_regression.db"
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
            DATA_DIR=self.db_path.parent,
            WIN_BOT_URL="http://winbot.test:8765",
            BOT_API_TOKEN=FAKE_BOT_TOKEN,
            BARK_BASE_URL="https://bark.test",
            BARK_DEVICE_KEY=FAKE_BARK_KEY,
            BARK_SOUND="bell",
        )
        settings.start()
        self.addCleanup(settings.stop)

        self.calls: Counter[str] = Counter()
        self.client_timeouts: list[float] = []
        self.http_handler = self._default_ok

        def make_client(timeout: float) -> httpx.AsyncClient:
            self.client_timeouts.append(timeout)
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
        self.app.include_router(wxbot.router)
        self.app.dependency_overrides[database.get_db] = test_db
        self.app.dependency_overrides[tasks.get_task_scheduler] = lambda: self.scheduler
        self.app.dependency_overrides[wxbot.get_http_client] = self._wxbot_client
        self.api = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://portal.test",
        )

    async def asyncTearDown(self) -> None:
        await self.api.aclose()

    async def _wxbot_client(self):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: self.http_handler(req))
        ) as client:
            yield client

    def _default_ok(self, request: httpx.Request) -> httpx.Response:
        self.calls[f"{request.url.host}{request.url.path}"] += 1
        return httpx.Response(200, json={"code": 200, "ok": True})

    def _create_db_task(self, **fields) -> int:
        defaults = {
            "trigger_type": "once",
            "run_at": datetime(2026, 12, 18, 9, 0, 0, tzinfo=timezone.utc).isoformat(),
            "timezone": "Australia/Sydney",
            "room_id": "room_default",
            "room_name": "测试房间",
            "task_type": "text",
            "content": "定时回归消息",
            "format_spec": "",
            "sources": "",
            "fallback_bark": True,
            "status": "PENDING",
        }
        defaults.update(fields)
        with self.session() as db:
            row = ScheduledTask(**defaults)
            db.add(row)
            db.commit()
            return row.id

    def _assert_no_secrets(self, text: str) -> None:
        for secret in (FAKE_BOT_TOKEN, FAKE_BARK_KEY):
            self.assertNotIn(secret, text)

    async def test_wxbot_202_accepted_does_not_fallback_to_bark_or_write_hub_logs(self) -> None:
        def on_202(request: httpx.Request) -> httpx.Response:
            self.calls[f"{request.url.host}{request.url.path}"] += 1
            if request.url.host == "winbot.test":
                return httpx.Response(202, json={"accepted": True, "queued": True})
            raise AssertionError("Bark fallback must not be called when WxBot returns 202")

        self.http_handler = on_202
        task_id = self._create_db_task(
            room_id="wxid_async_room",
            task_type="ai_prompt",
            content="生成今日播报",
            fallback_bark=True,
        )

        status = await self.scheduler.execute_task(task_id)
        self.assertEqual(status, "SENT_WECHAT")
        self.assertEqual(self.calls, Counter({"winbot.test/send": 1}))
        self.assertEqual(self.calls["bark.test/push"], 0)

        with self.session() as db:
            self.assertEqual(db.get(ScheduledTask, task_id).status, "SENT_WECHAT")
            # Scheduled task path is completely separate from Notification Hub logs
            self.assertEqual(db.query(NotificationLog).count(), 0)

    async def test_wxbot_failure_modes_fallback_once_and_respect_fallback_flag(self) -> None:
        bark_payloads: list[dict] = []

        async def scenario_handler(request: httpx.Request) -> httpx.Response:
            self.calls[f"{request.url.host}{request.url.path}"] += 1
            if request.url.host == "winbot.test":
                body = json.loads(request.content)
                room = body["room_id"]
                if room == "room_400":
                    return httpx.Response(400, json={"detail": "invalid_room"})
                if room == "room_503":
                    return httpx.Response(503, json={"detail": "game_mode"})
                if room == "room_timeout":
                    await asyncio.Event().wait()
                return httpx.Response(500, json={"detail": "error"})
            bark_payloads.append(json.loads(request.content))
            return httpx.Response(200, json={"code": 200})

        self.http_handler = scenario_handler

        # 1) WxBot 400 business rejection + fallback_bark=True -> 1 WxBot + 1 Bark
        t_400_fb = self._create_db_task(room_id="room_400", content="业务拒绝兜底", fallback_bark=True)
        self.assertEqual(await self.scheduler.execute_task(t_400_fb), "FALLBACK_BARK")
        self.assertEqual(self.calls, Counter({"winbot.test/send": 1, "bark.test/push": 1}))

        # 2) WxBot 503 + fallback_bark=False -> 1 WxBot + 0 Bark -> FAILED
        self.calls.clear()
        t_503_nofb = self._create_db_task(room_id="room_503", content="禁止回退", fallback_bark=False)
        self.assertEqual(await self.scheduler.execute_task(t_503_nofb), "FAILED")
        self.assertEqual(self.calls, Counter({"winbot.test/send": 1}))
        self.assertEqual(self.calls["bark.test/push"], 0)

        # 3) WxBot timeout + fallback_bark=False -> 1 WxBot + 0 Bark -> FAILED
        self.calls.clear()
        t_to_nofb = self._create_db_task(room_id="room_timeout", content="超时不回退", fallback_bark=False)
        with patch.object(wxbot_service, "WXBOT_TIMEOUT_SECONDS", 0.05):
            self.assertEqual(await self.scheduler.execute_task(t_to_nofb), "FAILED")
        self.assertEqual(self.calls, Counter({"winbot.test/send": 1}))

        # 4) Empty room_id + fallback_bark=False -> 0 WxBot + 0 Bark -> FAILED
        self.calls.clear()
        t_empty_nofb = self._create_db_task(room_id="", content="无房间无兜底", fallback_bark=False)
        self.assertEqual(await self.scheduler.execute_task(t_empty_nofb), "FAILED")
        self.assertEqual(self.calls, Counter())

        # 5) WIN_BOT_URL unconfigured + fallback_bark=True -> 0 WxBot + 1 Bark -> FALLBACK_BARK
        self.calls.clear()
        t_unconf = self._create_db_task(room_id="room_any", content="未配置WxBot", fallback_bark=True)
        with patch.object(config, "WIN_BOT_URL", ""):
            self.assertEqual(await self.scheduler.execute_task(t_unconf), "FALLBACK_BARK")
        self.assertEqual(self.calls, Counter({"bark.test/push": 1}))
        self.assertEqual(bark_payloads[-1]["body"], "[定时任务兜底] 未配置WxBot")

        # 6) Repeated scheduled Bark fallback is NOT suppressed by Notification Hub cooldown
        t_dup = self._create_db_task(room_id="room_400", content="业务拒绝兜底", fallback_bark=True)
        self.calls.clear()
        self.assertEqual(await self.scheduler.execute_task(t_dup), "FALLBACK_BARK")
        self.assertEqual(self.calls, Counter({"winbot.test/send": 1, "bark.test/push": 1}))
        with self.session() as db:
            self.assertEqual(db.query(NotificationLog).count(), 0)

    async def test_bark_fallback_rejection_timeout_and_unconfigured_redact_secrets(self) -> None:
        log_handler = _ListLogHandler()
        sched_logger = logging.getLogger("portal.task_scheduler")
        sched_logger.addHandler(log_handler)
        self.addCleanup(sched_logger.removeHandler, log_handler)

        # Case A: WxBot 503 -> Bark business rejection (HTTP 200 code=400) -> exactly 1 Bark call -> FAILED
        def bark_reject(request: httpx.Request) -> httpx.Response:
            self.calls[f"{request.url.host}{request.url.path}"] += 1
            if request.url.host == "winbot.test":
                return httpx.Response(503, json={"detail": f"busy {FAKE_BOT_TOKEN}"})
            return httpx.Response(200, json={"code": 400, "message": f"bad key {FAKE_BARK_KEY}"})

        self.http_handler = bark_reject
        t1 = self._create_db_task(room_id="r1", content="Bark拒绝测试", fallback_bark=True)
        self.assertEqual(await self.scheduler.execute_task(t1), "FAILED")
        self.assertEqual(self.calls, Counter({"winbot.test/send": 1, "bark.test/push": 1}))

        # Case B: WxBot 503 -> Bark ReadTimeout -> exactly 1 Bark call -> FAILED
        self.calls.clear()
        self.client_timeouts.clear()

        def bark_timeout(request: httpx.Request) -> httpx.Response:
            self.calls[f"{request.url.host}{request.url.path}"] += 1
            if request.url.host == "winbot.test":
                return httpx.Response(503)
            raise httpx.ReadTimeout("bark read timed out", request=request)

        self.http_handler = bark_timeout
        t2 = self._create_db_task(room_id="r2", content="Bark超时测试", fallback_bark=True)
        self.assertEqual(await self.scheduler.execute_task(t2), "FAILED")
        self.assertEqual(self.calls, Counter({"winbot.test/send": 1, "bark.test/push": 1}))
        self.assertEqual(
            self.client_timeouts,
            [wxbot_service.WXBOT_TIMEOUT_SECONDS, task_scheduler_module.BARK_FALLBACK_TIMEOUT_SECONDS],
        )

        # Case C: WxBot 503 -> Bark unconfigured -> 0 Bark calls -> FAILED
        self.calls.clear()
        t3 = self._create_db_task(room_id="r3", content="Bark未配置测试", fallback_bark=True)
        with patch.object(config, "BARK_DEVICE_KEY", ""):
            self.assertEqual(await self.scheduler.execute_task(t3), "FAILED")
        self.assertEqual(self.calls, Counter({"winbot.test/send": 1}))

        # Logs must not leak FAKE_BARK_KEY or FAKE_BOT_TOKEN
        self._assert_no_secrets(log_handler.combined())

    async def test_restart_skips_completed_or_failed_once_tasks_and_sydney_dst_transitions(self) -> None:
        future = "2030-05-01T09:00:00+10:00"
        t_pending = self._create_db_task(trigger_type="once", run_at=future, status="PENDING")
        t_sent = self._create_db_task(trigger_type="once", run_at=future, status="SENT_WECHAT")
        t_fb = self._create_db_task(trigger_type="once", run_at=future, status="FALLBACK_BARK")
        t_failed = self._create_db_task(trigger_type="once", run_at=future, status="FAILED")
        t_cron = self._create_db_task(trigger_type="cron", run_at="0 9 * * *", status="FALLBACK_BARK")

        restarted = TaskSchedulerService(session_factory=self.session)
        restored_count = restarted.start()
        try:
            self.assertEqual(restored_count, 2)
            self.assertIsNotNone(restarted._scheduler.get_job(job_id_for_task(t_pending)))
            self.assertIsNotNone(restarted._scheduler.get_job(job_id_for_task(t_cron)))
            for skipped_id in (t_sent, t_fb, t_failed):
                self.assertIsNone(restarted._scheduler.get_job(job_id_for_task(skipped_id)))
        finally:
            restarted.shutdown()

        # Verify Australia/Sydney cron trigger shifts cleanly across DST end (Apr) and start (Oct)
        trigger = build_trigger("cron", "0 9 * * *", "Australia/Sydney")
        before_dst_end = datetime(2026, 4, 4, 0, 0, 0, tzinfo=timezone(timedelta(hours=11)))
        after_dst_end = datetime(2026, 4, 5, 4, 0, 0, tzinfo=timezone(timedelta(hours=10)))
        before_dst_start = datetime(2026, 10, 3, 0, 0, 0, tzinfo=timezone(timedelta(hours=10)))
        after_dst_start = datetime(2026, 10, 4, 4, 0, 0, tzinfo=timezone(timedelta(hours=11)))

        fire_aedt = trigger.get_next_fire_time(None, before_dst_end)
        fire_aest = trigger.get_next_fire_time(None, after_dst_end)
        fire_pre_oct = trigger.get_next_fire_time(None, before_dst_start)
        fire_post_oct = trigger.get_next_fire_time(None, after_dst_start)

        self.assertEqual(fire_aedt.isoformat(), "2026-04-04T09:00:00+11:00")
        self.assertEqual(fire_aest.isoformat(), "2026-04-05T09:00:00+10:00")
        self.assertEqual(fire_pre_oct.isoformat(), "2026-10-03T09:00:00+10:00")
        self.assertEqual(fire_post_oct.isoformat(), "2026-10-04T09:00:00+11:00")

    async def test_wxbot_proxy_errors_and_timeouts_redact_bot_token(self) -> None:
        headers = {"Authorization": f"Bearer {FAKE_BOT_TOKEN}"}

        # 1) /toggle HTTP 500 with token echoed in upstream body -> 503, no secret leaked
        def on_500(request: httpx.Request) -> httpx.Response:
            self.calls[f"{request.url.host}{request.url.path}"] += 1
            return httpx.Response(500, text=f"upstream failed token={FAKE_BOT_TOKEN}")

        self.http_handler = on_500
        res = await self.api.post("/api/wxbot/toggle", headers=headers, json={"enabled": False})
        self.assertEqual(res.status_code, 503)
        self.assertEqual(self.calls, Counter({"winbot.test/control": 1}))
        self._assert_no_secrets(res.text)

        # 2) /toggle timeout -> 503, 1 upstream call, no secret leaked
        self.calls.clear()

        async def on_hang(request: httpx.Request) -> httpx.Response:
            self.calls[f"{request.url.host}{request.url.path}"] += 1
            await asyncio.Event().wait()

        self.http_handler = on_hang
        with patch.object(wxbot_service, "WXBOT_TIMEOUT_SECONDS", 0.05):
            res_to = await self.api.post("/api/wxbot/toggle", headers=headers, json={"enabled": True})
        self.assertEqual(res_to.status_code, 503)
        self.assertEqual(self.calls, Counter({"winbot.test/control": 1}))
        self._assert_no_secrets(res_to.text)

        # 3) /status malformed JSON containing token -> 200 {"online": False}, no secret leaked
        self.calls.clear()
        self.http_handler = lambda req: (
            self.calls.update([f"{req.url.host}{req.url.path}"])
            or httpx.Response(200, content=f"not-json {FAKE_BOT_TOKEN}".encode())
        )
        res_bad = await self.api.get("/api/wxbot/status", headers=headers)
        self.assertEqual(res_bad.status_code, 200)
        self.assertEqual(res_bad.json(), {"online": False})
        self.assertEqual(self.calls, Counter({"winbot.test/status": 1}))
        self._assert_no_secrets(res_bad.text)


class CiStandaloneBarkRegressionTests(unittest.TestCase):
    """Path 3: CI/Deploy standalone Bark sender (scripts/pipeline_notify.py)."""

    def _run_cli(
        self,
        argv: list[str],
        *,
        env: dict[str, str],
        conn_mock: MagicMock,
    ) -> tuple[int, str, str]:
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with patch.dict(os.environ, env, clear=True), \
                patch("sys.argv", ["pipeline_notify.py", *argv]), \
                patch("http.client.HTTPSConnection", conn_mock), \
                redirect_stdout(stdout_buf), \
                redirect_stderr(stderr_buf):
            code = pipeline_notify.main()
        out, err = stdout_buf.getvalue(), stderr_buf.getvalue()
        self.assertNotIn(FAKE_CI_BARK_KEY, out)
        self.assertNotIn(FAKE_CI_BARK_KEY, err)
        return code, out, err

    def test_ci_custom_base_path_levels_and_no_dotenv_read(self) -> None:
        conn_cls = MagicMock()
        response = conn_cls.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"code": 200, "message": "success"}'

        env = {
            "BARK_DEVICE_KEY": FAKE_CI_BARK_KEY,
            "BARK_BASE_URL": "https://bark.ci.test:8443/subpath/",
        }
        with patch("dotenv.load_dotenv") as mock_dotenv:
            for result_state, expected_title_suffix in (("cancelled", "取消"), ("skipped", "跳过")):
                conn_cls.reset_mock()
                code, out, err = self._run_cli(
                    ["ci", result_state, "abcdef123456", "步骤详情"],
                    env=env,
                    conn_mock=conn_cls,
                )
                self.assertEqual(code, 0)
                self.assertEqual(out, "")
                self.assertEqual(err, "")
                mock_dotenv.assert_not_called()
                conn_cls.assert_called_once_with("bark.ci.test", 8443, timeout=5)
                req_call = conn_cls.return_value.request.call_args
                self.assertEqual(req_call.args[0], "POST")
                self.assertEqual(req_call.args[1], "/subpath/push")
                sent_payload = json.loads(req_call.args[2].decode())
                self.assertEqual(sent_payload["device_key"], FAKE_CI_BARK_KEY)
                self.assertEqual(sent_payload["level"], "active")
                self.assertEqual(sent_payload["group"], "pi-ci")
                self.assertIn(expected_title_suffix, sent_payload["title"])
                conn_cls.return_value.close.assert_called_once()

    def test_ci_business_rejection_http_error_redirect_malformed_json_and_timeout(self) -> None:
        env = {
            "BARK_DEVICE_KEY": FAKE_CI_BARK_KEY,
            "BARK_BASE_URL": "https://bark.ci.test",
        }
        scenarios = [
            ("business_reject", 200, f'{{"code": 400, "message": "bad {FAKE_CI_BARK_KEY}"}}'.encode(), None),
            ("http_503", 503, f"service unavailable {FAKE_CI_BARK_KEY}".encode(), None),
            ("redirect_302", 302, f"redirect {FAKE_CI_BARK_KEY}".encode(), None),
            ("malformed_json", 200, f"<html>{FAKE_CI_BARK_KEY}</html>".encode(), None),
            ("socket_timeout", None, None, TimeoutError(f"timed out {FAKE_CI_BARK_KEY}")),
        ]
        for label, status, body, exc in scenarios:
            with self.subTest(scenario=label):
                conn_cls = MagicMock()
                if exc is not None:
                    conn_cls.return_value.getresponse.side_effect = exc
                else:
                    resp = conn_cls.return_value.getresponse.return_value
                    resp.status = status
                    resp.read.return_value = body

                code, out, err = self._run_cli(
                    ["ci", "failure", "deadbeef9999", "后端测试"],
                    env=env,
                    conn_mock=conn_cls,
                )
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertIn("Bark delivery not confirmed.", err)
                self.assertEqual(conn_cls.call_count, 1)
                self.assertEqual(conn_cls.return_value.request.call_count, 1)
                conn_cls.return_value.close.assert_called_once()

    def test_ci_rejects_unsafe_base_urls_without_connecting_or_leaking_secrets(self) -> None:
        unsafe_urls = [
            f"http://bark.ci.test/{FAKE_CI_BARK_KEY}",
            f"https://user:{FAKE_CI_BARK_KEY}@bark.ci.test",
            f"https://bark.ci.test?token={FAKE_CI_BARK_KEY}",
            f"https://bark.ci.test#{FAKE_CI_BARK_KEY}",
        ]
        for bad_url in unsafe_urls:
            with self.subTest(base_url=bad_url):
                conn_cls = MagicMock()
                code, out, err = self._run_cli(
                    ["ci", "success", "1122334455", "ok"],
                    env={"BARK_DEVICE_KEY": FAKE_CI_BARK_KEY, "BARK_BASE_URL": bad_url},
                    conn_mock=conn_cls,
                )
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertIn("Bark delivery not confirmed.", err)
                conn_cls.assert_not_called()


if __name__ == "__main__":
    unittest.main()
