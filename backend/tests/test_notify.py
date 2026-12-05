"""Offline Notification Hub integration tests, using a temporary on-disk SQLite DB."""
import asyncio
from collections import Counter
from datetime import timedelta
import json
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
from backend.app.models import NotificationLog, User, utc_now
from backend.app.routers import notify
from backend.app.security import create_signed_token
from backend.app.services.notify import hub


ROOT = "/api/v1/notify"
MESSAGE = {"source": "myplan-watcher", "title": "测试告警", "body": "第一行\n第二行"}
HEADERS = {"X-Notify-Key": "test-hub-key"}


class NotificationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "dashboard.db"
        self.engine = create_engine(f"sqlite:///{self.path}", connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)
        event.listen(self.engine, "connect", database._set_sqlite_pragma)
        database.Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)
        settings = patch.multiple(
            config, DATA_DIR=self.path.parent, NOTIFY_API_KEY=HEADERS["X-Notify-Key"],
            NOTIFY_ROUTES={"info": ["wxpusher"], "warning": ["wxpusher"], "critical": ["wxpusher", "bark"]},
            WXPUSHER_APP_TOKEN="app-token", WXPUSHER_UID="UID_test",
            BARK_BASE_URL="https://bark.test", BARK_DEVICE_KEY="device-key",
            BARK_SOUND="bell", WECOM_CORP_ID="",
            WIN_WX_RELAY_URL="http://relay.test/notify", WIN_WX_RELAY_TOKEN="relay-token",
        )
        settings.start()
        self.addCleanup(settings.stop)

        def test_db():
            with self.session() as db:
                yield db

        self.app = FastAPI()
        self.app.include_router(notify.router)
        self.app.dependency_overrides[database.get_db] = test_db
        self.calls = Counter()
        self.mock_http(self.success)
        self.api = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://hub.test")

    async def asyncTearDown(self):
        await self.api.aclose()

    def mock_http(self, handler):
        async def get_client():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                yield client
        self.app.dependency_overrides[notify.get_http_client] = get_client

    def success(self, request):
        self.calls[request.url.host] += 1
        if request.url.host == "wxpusher.zjiecode.com":
            return httpx.Response(200, json={"code": 1000, "data": [{"code": 1000}]})
        return httpx.Response(200, json={"code": 200})

    async def send(self, **fields):
        return await self.api.post(ROOT, headers=HEADERS, json={**MESSAGE, **fields})

    async def test_auth_health_and_existing_admin(self):
        for headers in ({}, {"Authorization": "Bearer wrong"}, {"X-Notify-Key": "wrong"}):
            self.assertEqual((await self.api.post(ROOT, headers=headers, json=MESSAGE)).status_code, 401)
            self.assertEqual((await self.api.get(ROOT + "/logs", headers=headers)).status_code, 401)
        self.assertEqual((await self.api.get(ROOT + "/health")).json(),
                         {"channels": ["wxpusher", "bark", "win_wx_relay"]})
        with self.session() as db:
            user = User(username="test-admin", password_hash="unused", role="admin")
            db.add(user)
            db.commit()
            self.api.cookies.set(config.SESSION_COOKIE_NAME, create_signed_token({"user_id": user.id}))
        self.assertEqual((await self.api.get(ROOT + "/logs")).status_code, 200)
        self.assertEqual((await self.api.post(ROOT, json=MESSAGE)).status_code, 401)
        with patch.object(config, "NOTIFY_API_KEY", ""):
            self.assertEqual((await self.send()).status_code, 401)
        self.assertFalse(self.calls)
        response = await self.api.post(ROOT, headers={"Authorization": "Bearer test-hub-key"}, json=MESSAGE)
        self.assertEqual(response.json()["status"], "sent")

    async def test_critical_fanout_and_timeout(self):
        arrived = set()
        all_started = asyncio.Event()
        bark_payloads, relay_payloads = [], []

        async def slow_relay(request):
            host = request.url.host
            arrived.add(host)
            if len(arrived) == 3:
                all_started.set()
            await all_started.wait()  # serial delivery would time out here
            if host == "relay.test":
                self.calls[host] += 1
                relay_payloads.append((request.headers["authorization"], json.loads(request.content)))
                await asyncio.Event().wait()  # cancelled by the per-attempt deadline
            if host == "bark.test":
                bark_payloads.append(json.loads(request.content))
            return self.success(request)

        self.mock_http(slow_relay)
        routes = {"critical": ["wxpusher", "bark", "win_wx_relay"]}
        with patch.object(config, "NOTIFY_ROUTES", routes), patch.object(hub, "ATTEMPT_TIMEOUT", 0.1):
            result = (await self.send(level="critical", dedup_key="alarm", cooldown_sec=60)).json()
            again = (await self.send(level="critical", dedup_key="alarm", cooldown_sec=60)).json()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(again["status"], "suppressed")
        self.assertEqual(result["delivery_results"]["win_wx_relay"],
                         {"status": "failed", "reason": "timeout", "attempts": 2})
        self.assertEqual(self.calls, {"relay.test": 2, "bark.test": 1, "wxpusher.zjiecode.com": 1})
        self.assertEqual(bark_payloads, [{"level": "timeSensitive", "title": MESSAGE["title"],
                                         "body": MESSAGE["body"], "device_key": "device-key",
                                         "group": "myplan-watcher-alert", "sound": "bell"}])
        self.assertEqual(relay_payloads[0], ("Bearer relay-token", {**MESSAGE, "level": "critical"}))

    async def test_bark_defaults_and_overrides(self):
        payloads = []

        def record(request):
            payloads.append(json.loads(request.content))
            return self.success(request)

        self.mock_http(record)
        with patch.object(config, "BARK_SOUND", ""):
            for level, native, suffix in (("info", "passive", "info"), ("warning", "active", "alert"),
                                          ("critical", "timeSensitive", "alert")):
                result = await self.send(level=level, channels=["bark"], bark_id="", bark_call=False)
                self.assertEqual(result.json()["status"], "sent")
                self.assertEqual(payloads[-1], {"device_key": "device-key", "title": MESSAGE["title"],
                                 "body": MESSAGE["body"], "level": native, "group": f"myplan-watcher-{suffix}"})
        for native in ("passive", "active", "timeSensitive", "critical"):
            archive = native != "active"
            result = await self.send(channels=["bark"], bark_level=native, bark_id="myplan-heartbeat",
                                     bark_sound="silence", bark_group="myplan", bark_url="https://example.test/",
                                     bark_is_archive=archive, bark_call=True)
            self.assertEqual(result.json()["status"], "sent")
            self.assertEqual(payloads[-1], {"device_key": "device-key", "title": MESSAGE["title"],
                             "body": MESSAGE["body"], "level": native, "group": "myplan", "sound": "silence",
                             "id": "myplan-heartbeat", "url": "https://example.test/",
                             "isArchive": int(archive), "call": 1})
            self.assertIs(type(payloads[-1]["isArchive"]), int)
            self.assertIs(type(payloads[-1]["call"]), int)
        self.assertEqual((await self.send(bark_level="urgent")).status_code, 422)

    async def test_concurrent_cooldown_and_persisted_pages(self):
        async def delayed(request):
            await asyncio.sleep(0.05)
            return self.success(request)
        self.mock_http(delayed)
        fields = {"cooldown_sec": 60, "dedup_key": "same-event"}
        responses = await asyncio.gather(self.send(**fields), self.send(**fields), self.send(**fields))
        self.assertCountEqual([r.json()["status"] for r in responses], ["sent", "suppressed", "suppressed"])
        self.assertEqual(sum(self.calls.values()), 1)
        with sqlite3.connect(self.path) as db:
            rows = db.execute("SELECT id,channels_requested,delivery_results,status FROM notification_logs "
                              "ORDER BY id DESC").fetchall()
        self.assertEqual(len(rows), 3)
        for page, row in enumerate(rows, start=1):
            logs = (await self.api.get(ROOT + "/logs", params={"page": page, "page_size": 1},
                                       headers=HEADERS)).json()
            self.assertEqual(logs["total"], 3)
            item, = logs["items"]
            self.assertEqual([item["id"], item["channels_requested"], item["delivery_results"], item["status"]],
                             [row[0], json.loads(row[1]), json.loads(row[2]), row[3]])
            self.assertEqual(item["body"], MESSAGE["body"])
            self.assertEqual(item["dedup_key"], "same-event")
        with self.session() as db:
            db.query(NotificationLog).filter_by(status="sent").update({"created_at": utc_now() - timedelta(minutes=2)})
            db.commit()
        self.assertEqual((await self.send(**fields)).json()["status"], "sent")

    async def test_no_configured_target_and_failed_attempt_do_not_start_cooldown(self):
        fields = {"dedup_key": "alarm", "cooldown_sec": 60}
        with patch.object(config, "WXPUSHER_UID", ""):
            result = await self.send(**fields)
            self.assertEqual(result.status_code, 503)
            self.assertEqual(result.json()["error"], "no_configured_channels")
            self.assertEqual(result.json()["delivery_results"]["wxpusher"]["reason"], "not_configured")
            self.assertEqual((await self.send(level="critical")).json()["status"], "sent")
        self.mock_http(lambda request: httpx.Response(200, json={"code": 1000, "data": [{"code": 1001}]}))
        result = await self.send(**fields)
        self.assertEqual(result.status_code, 502)
        self.assertEqual(result.json()["delivery_results"]["wxpusher"],
                         {"status": "failed", "attempts": 2, "reason": "recipient_rejected"})
        self.mock_http(self.success)
        self.assertEqual((await self.send(**fields)).json()["status"], "sent")
        logs = (await self.api.get(ROOT + "/logs", headers=HEADERS)).json()
        self.assertEqual([r["status"] for r in logs["items"]], ["sent", "failed", "sent", "failed"])

    async def test_wecom_proxy_and_retry(self):
        requests = []

        def handler(request):
            requests.append(request)
            if request.method == "GET":
                return httpx.Response(200, json={"errcode": 0, "access_token": "upstream-secret"})
            if len(requests) == 2:
                return httpx.Response(503)
            return httpx.Response(200, json={"errcode": 0})

        self.mock_http(handler)
        with patch.multiple(config, WECOM_CORP_ID="corp", WECOM_CORP_SECRET="secret",
                            WECOM_AGENT_ID="42", WECOM_TO_USER="member",
                            WECOM_API_BASE_URL="https://proxy.test/wecom"):
            result = await self.send(channels=["wecom", "wecom"])
        self.assertEqual(result.json()["delivery_results"], {"wecom": {"status": "sent", "attempts": 2, "reason": None}})
        self.assertEqual([r.url.path for r in requests], ["/wecom/cgi-bin/gettoken", "/wecom/cgi-bin/message/send"] * 2)
        self.assertTrue(all(r.url.host == "proxy.test" for r in requests))
        self.assertEqual(requests[0].url.params["corpsecret"], "secret")
        self.assertEqual(requests[-1].url.params["access_token"], "upstream-secret")
        self.assertEqual(json.loads(requests[-1].content)["agentid"], 42)
        self.assertNotIn("secret", (await self.api.get(ROOT + "/logs", headers=HEADERS)).text)
