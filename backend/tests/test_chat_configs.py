"""Unit and integration tests for bidirectional wxbot chat-config API (PI_CHAT_CONFIG_API.md)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from backend.app import config, database
from backend.app.models import ScheduledTask, User
from backend.app.routers import chat_configs, wxbot
from backend.app.security import create_signed_token
from backend.app.services import wxbot as wxbot_service

BOT_TOKEN = "test-chat-config-secret"
AUTH_HEADER = {"Authorization": f"Bearer {BOT_TOKEN}"}


class ChatConfigApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db_path = Path(folder.name) / "dashboard.db"
        self.engine = create_engine(
            f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
        )
        self.addCleanup(self.engine.dispose)
        event.listen(self.engine, "connect", database._set_sqlite_pragma)
        database.Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)

        settings = patch.multiple(
            config,
            WIN_BOT_URL="http://winbot.test:8765",
            BOT_API_TOKEN=BOT_TOKEN,
        )
        settings.start()
        self.addCleanup(settings.stop)

        def test_db():
            with self.session() as db:
                yield db

        self.app = FastAPI()
        self.app.include_router(wxbot.router)
        self.app.include_router(chat_configs.router)
        self.app.dependency_overrides[database.get_db] = test_db
        self.api = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://portal.test",
        )

    async def asyncTearDown(self):
        await self.api.aclose()

    def mock_bot(self, handler):
        async def get_client():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                yield client

        self.app.dependency_overrides[wxbot.get_http_client] = get_client
        self.app.dependency_overrides[chat_configs.get_http_client] = get_client

    async def test_auth_required_for_all_endpoints(self):
        self.mock_bot(lambda _req: httpx.Response(200, json={"ok": True, "chats": []}))

        for headers in ({}, {"Authorization": "Bearer wrong"}):
            self.assertEqual((await self.api.get("/api/chat-configs", headers=headers)).status_code, 401)
            self.assertEqual(
                (await self.api.post("/api/chat-configs", headers=headers, json={"room_id": "a@chatroom", "enthusiasm": 60})).status_code,
                401,
            )
            self.assertEqual((await self.api.get("/api/wxbot/chats", headers=headers)).status_code, 401)
            self.assertEqual(
                (await self.api.post("/api/wxbot/chat-configs/sync", headers=headers, json={"mode": "replace"})).status_code,
                401,
            )

        # Admin cookie succeeds
        with self.session() as db:
            admin = User(username="admin", password_hash="unused", role="admin")
            db.add(admin)
            db.commit()
            self.api.cookies.set(config.SESSION_COOKIE_NAME, create_signed_token({"user_id": admin.id}))

        res = await self.api.get("/api/chat-configs")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["version"], 1)

    async def test_pull_and_304_since_version(self):
        res = await self.api.get("/api/chat-configs", headers=AUTH_HEADER)
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["version"], 1)
        self.assertEqual(body["defaults"]["enthusiasm"], 50)
        self.assertEqual(body["defaults"]["persona_preset"], "default")
        self.assertIsNone(body["defaults"]["temperature"])
        self.assertEqual(body["chats"], {})

        # Unchanged -> 304 Not Modified
        res_304 = await self.api.get("/api/chat-configs?since_version=1", headers=AUTH_HEADER)
        self.assertEqual(res_304.status_code, 304)
        self.assertEqual(res_304.content, b"")

        # Older version -> 200 OK
        res_200 = await self.api.get("/api/chat-configs?since_version=0", headers=AUTH_HEADER)
        self.assertEqual(res_200.status_code, 200)

    async def test_wechat_cmd_writeback_merges_and_prevents_loop(self):
        pushed_requests = []

        def handler(request: httpx.Request):
            pushed_requests.append((request.method, request.url.path, json.loads(request.content)))
            return httpx.Response(200, json={"ok": True})

        self.mock_bot(handler)

        # 1st write-back from WeChat /热情 & /规则
        r1 = await self.api.post(
            "/api/chat-configs",
            headers=AUTH_HEADER,
            json={
                "room_id": "18805451417@chatroom",
                "source": "wechat_cmd",
                "display_name": "松江区睡觉集中营",
                "enthusiasm": 85,
                "reply_rules": "吹水可以回复，聊工作正事不插嘴",
            },
        )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(
            r1.json(),
            {"ok": True, "version": 2, "room_id": "18805451417@chatroom"},
        )
        # Must NOT push back to Windows
        self.assertEqual(pushed_requests, [])

        # 2nd partial write-back preserves enthusiasm & reply_rules
        r2 = await self.api.post(
            "/api/chat-configs",
            headers=AUTH_HEADER,
            json={
                "room_id": "18805451417@chatroom",
                "source": "wechat_cmd",
                "persona_preset": "sharp_tongue",
                "temperature": 0.9,
            },
        )
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["version"], 3)
        self.assertEqual(pushed_requests, [])

        pulled = (await self.api.get("/api/chat-configs", headers=AUTH_HEADER)).json()
        self.assertEqual(pulled["version"], 3)
        room = pulled["chats"]["18805451417@chatroom"]
        self.assertEqual(room["display_name"], "松江区睡觉集中营")
        self.assertEqual(room["enthusiasm"], 85)
        self.assertEqual(room["reply_rules"], "吹水可以回复，聊工作正事不插嘴")
        self.assertEqual(room["persona_preset"], "sharp_tongue")
        self.assertEqual(room["temperature"], 0.9)

        # Reset from WeChat /重置设定 removes override & bumps version without loop
        r3 = await self.api.post(
            "/api/chat-configs",
            headers=AUTH_HEADER,
            json={"room_id": "18805451417@chatroom", "source": "wechat_cmd", "reset": True},
        )
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.json()["version"], 4)
        self.assertEqual(pushed_requests, [])

        pulled_after_reset = (await self.api.get("/api/chat-configs", headers=AUTH_HEADER)).json()
        self.assertNotIn("18805451417@chatroom", pulled_after_reset["chats"])

    async def test_web_ui_save_pushes_to_windows_and_survives_offline(self):
        captured = []

        def handler(request: httpx.Request):
            captured.append((request.url.path, request.headers.get("authorization"), json.loads(request.content)))
            return httpx.Response(200, json={"ok": True})

        self.mock_bot(handler)

        r1 = await self.api.post(
            "/api/chat-configs",
            headers=AUTH_HEADER,
            json={
                "room_id": "18805451417@chatroom",
                "source": "web_ui",
                "display_name": "松江区睡觉集中营",
                "enthusiasm": 80,
                "temperature": 0.85,
                "persona_preset": "sharp_tongue",
                "persona_prompt": "说话嘴毒但靠谱",
                "reply_rules": "吹水积极回复",
                "style_card": {"tone": "witty", "tags": ["损友"]},
                "max_reply_chars": 200,
            },
        )
        self.assertEqual(r1.status_code, 200)
        body = r1.json()
        self.assertTrue(body["ok"])
        self.assertTrue(body["pushed"])
        self.assertEqual(body["version"], 2)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0][0], "/chat-configs")
        self.assertEqual(captured[0][1], f"Bearer {BOT_TOKEN}")
        self.assertEqual(captured[0][2]["version"], 2)
        self.assertEqual(captured[0][2]["enthusiasm"], 80)

        # Windows goes offline -> save STILL succeeds and persists to SQLite without rollback
        def offline(_req):
            raise httpx.ConnectError("offline")

        self.mock_bot(offline)
        r2 = await self.api.post(
            "/api/chat-configs",
            headers=AUTH_HEADER,
            json={
                "room_id": "wxid_friend1",
                "source": "web_ui",
                "display_name": "Billy",
                "enthusiasm": 35,
            },
        )
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.json()["ok"])
        self.assertFalse(r2.json()["pushed"])
        self.assertEqual(r2.json()["version"], 3)

        pulled = (await self.api.get("/api/chat-configs", headers=AUTH_HEADER)).json()
        self.assertEqual(pulled["chats"]["wxid_friend1"]["enthusiasm"], 35)

    async def test_defaults_update_cascades_and_pushes_replace(self):
        captured = []

        def handler(request: httpx.Request):
            captured.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True})

        self.mock_bot(handler)

        # Room overrides only reply_rules (does NOT override enthusiasm)
        await self.api.post(
            "/api/chat-configs",
            headers=AUTH_HEADER,
            json={
                "room_id": "group1@chatroom",
                "source": "wechat_cmd",
                "reply_rules": "冷场暖场",
            },
        )

        # Update global defaults.enthusiasm -> 65
        res = await self.api.post(
            "/api/chat-configs",
            headers=AUTH_HEADER,
            json={"source": "web_ui", "defaults": {"enthusiasm": 65, "persona_preset": "cheerful"}},
        )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["pushed"])
        self.assertEqual(captured[-1]["mode"], "replace")
        self.assertEqual(captured[-1]["defaults"]["enthusiasm"], 65)
        # Room inherited the new default enthusiasm while keeping its own reply_rules
        self.assertEqual(captured[-1]["chats"]["group1@chatroom"]["enthusiasm"], 65)
        self.assertEqual(captured[-1]["chats"]["group1@chatroom"]["reply_rules"], "冷场暖场")

    async def test_validation_rejects_invalid_fields(self):
        invalid_payloads = [
            {"room_id": "g@chatroom", "enthusiasm": 101},
            {"room_id": "g@chatroom", "enthusiasm": -1},
            {"room_id": "g@chatroom", "enthusiasm": True},
            {"room_id": "g@chatroom", "temperature": 1.6},
            {"room_id": "g@chatroom", "temperature": -0.1},
            {"room_id": "g@chatroom", "persona_preset": "nonexistent"},
            {"room_id": "g@chatroom", "max_reply_chars": 30},
            {"room_id": "g@chatroom", "max_reply_chars": 900},
            {"room_id": "g@chatroom", "display_name": "x" * 121},
            {"room_id": "g@chatroom", "persona_prompt": "x" * 2001},
            {"room_id": "g@chatroom", "reply_rules": "x" * 2001},
            {"room_id": "g@chatroom", "style_card": "x" * 4001},
            {"room_id": "g@chatroom", "style_card": {"big": "x" * 6001}},
            {"room_id": "g@chatroom"},  # no fields
        ]
        for payload in invalid_payloads:
            res = await self.api.post("/api/chat-configs", headers=AUTH_HEADER, json=payload)
            self.assertEqual(res.status_code, 400, msg=f"Expected 400 for {payload}")

    async def test_merged_chats_list_and_manual_sync(self):
        # Seed a scheduled task room & a Pi DB override room
        with self.session() as db:
            db.add(
                ScheduledTask(
                    trigger_type="cron",
                    run_at="0 9 * * *",
                    timezone="Australia/Sydney",
                    room_id="wxid_task_only",
                    room_name="定时对象",
                    task_type="text",
                    content="早安",
                    fallback_bark=True,
                    status="PENDING",
                )
            )
            db.commit()

        await self.api.post(
            "/api/chat-configs",
            headers=AUTH_HEADER,
            json={
                "room_id": "18805451417@chatroom",
                "source": "wechat_cmd",
                "display_name": "松江区睡觉集中营",
                "enthusiasm": 88,
            },
        )

        # Mock Windows online /chats and /chat-configs
        sync_captured = []

        def handler(request: httpx.Request):
            if request.url.path == "/chats":
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "version": 2,
                        "chats": [
                            {
                                "room_id": "18805451417@chatroom",
                                "chat_type": "group",
                                "display_name": "松江区睡觉集中营",
                                "has_override": True,
                            },
                            {
                                "room_id": "wxid_live_friend",
                                "chat_type": "private",
                                "display_name": "张三",
                                "has_override": False,
                            },
                        ],
                    },
                )
            if request.url.path == "/chat-configs":
                sync_captured.append(json.loads(request.content))
                return httpx.Response(200, json={"ok": True})
            if request.url.path == "/status":
                return httpx.Response(
                    200,
                    json={"enabled": True, "game_mode": False, "uptime_s": 3621, "chat_config_version": 2},
                )
            return httpx.Response(404)

        self.mock_bot(handler)

        res = await self.api.get("/api/wxbot/chats", headers=AUTH_HEADER)
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data["wxbot_online"])
        self.assertEqual(data["version"], 2)
        by_id = {c["room_id"]: c for c in data["chats"]}
        self.assertIn("18805451417@chatroom", by_id)
        self.assertIn("wxid_live_friend", by_id)
        self.assertIn("wxid_task_only", by_id)
        self.assertTrue(by_id["18805451417@chatroom"]["has_override"])
        self.assertEqual(by_id["18805451417@chatroom"]["effective_config"]["enthusiasm"], 88)
        self.assertFalse(by_id["wxid_live_friend"]["has_override"])

        # Status passthrough includes chat_config_version & uptime_s
        st = (await self.api.get("/api/wxbot/status", headers=AUTH_HEADER)).json()
        self.assertEqual(st["chat_config_version"], 2)
        self.assertEqual(st["uptime_s"], 3621)

        # Manual sync: replace & pull
        r_rep = await self.api.post("/api/wxbot/chat-configs/sync", headers=AUTH_HEADER, json={"mode": "replace"})
        self.assertEqual(r_rep.status_code, 200)
        self.assertEqual(sync_captured[0]["mode"], "replace")

        r_pull = await self.api.post("/api/wxbot/chat-configs/sync", headers=AUTH_HEADER, json={"mode": "pull"})
        self.assertEqual(r_pull.status_code, 200)
        self.assertEqual(sync_captured[1], {"action": "pull", "force": True})

        # Offline fallback on /api/wxbot/chats & 503 on sync
        async def timeout_handler(_req):
            await asyncio.Event().wait()

        self.mock_bot(timeout_handler)
        with patch.object(wxbot_service, "WXBOT_TIMEOUT_SECONDS", 0.05):
            r_off = await self.api.get("/api/wxbot/chats", headers=AUTH_HEADER)
            self.assertEqual(r_off.status_code, 200)
            self.assertFalse(r_off.json()["wxbot_online"])
            self.assertGreaterEqual(len(r_off.json()["chats"]), 2)

            r_sync_off = await self.api.post("/api/wxbot/chat-configs/sync", headers=AUTH_HEADER, json={"mode": "replace"})
            self.assertEqual(r_sync_off.status_code, 503)

    async def test_memories_proxy_endpoints_auth_get_post_and_errors(self):
        captured = []

        def handler(request: httpx.Request):
            body = json.loads(request.content) if request.content else None
            captured.append((request.method, request.url.path, dict(request.url.params), request.headers.get("authorization"), body))

            if request.method == "GET" and request.url.path == "/memories":
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "memories": [
                            {
                                "room_id": "18805451417@chatroom",
                                "display_name": "松江区睡觉集中营",
                                "chat_type": "group",
                                "monitored": True,
                                "rules_count": 2,
                                "profiles_count": 3,
                                "has_summary": True,
                                "summary_preview": "大家在聊周末聚餐",
                                "messages_since_summary": 5,
                                "pending_lines_count": 4,
                                "last_summary_at": "2026-12-18T10:00:00Z",
                                "updated_at": "2026-12-18T10:05:00Z",
                            }
                        ],
                    },
                )

            if request.method == "GET" and request.url.path == "/memories/18805451417@chatroom":
                mem = {
                    "room_id": "18805451417@chatroom",
                    "display_name": "松江区睡觉集中营",
                    "chat_type": "group",
                    "persistent_rules": ["聊工作不插嘴"],
                    "member_profiles": {
                        "wxid_alice": {"nick": "Alice", "traits": ["爱喝咖啡"], "updated_at": "2026-12-18T09:00:00Z"}
                    },
                    "rolling_summary": "大家在聊周末聚餐",
                    "messages_since_summary": 5,
                    "pending_lines_count": 2,
                    "last_summary_at": "2026-12-18T10:00:00Z",
                    "updated_at": "2026-12-18T10:05:00Z",
                }
                if request.url.params.get("include_pending") == "1":
                    mem["pending_summary_lines"] = ["Alice: 周六吃火锅吗", "Bob: 可以"]
                return httpx.Response(200, json={"ok": True, "memory": mem})

            if request.method == "POST" and request.url.path == "/memories/18805451417@chatroom":
                if body and body.get("action") == "bad_action":
                    return httpx.Response(400, json={"ok": False, "error": "invalid action"})
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "memory": {
                            "room_id": "18805451417@chatroom",
                            "display_name": "松江区睡觉集中营",
                            "chat_type": "group",
                            "persistent_rules": ["聊工作不插嘴", "吹水积极回复"],
                            "member_profiles": {},
                            "rolling_summary": "已更新",
                            "messages_since_summary": 0,
                            "pending_lines_count": 0,
                        },
                    },
                )
            return httpx.Response(404)

        self.mock_bot(handler)

        # 1. Auth guard
        self.assertEqual((await self.api.get("/api/wxbot/memories")).status_code, 401)
        self.assertEqual((await self.api.get("/api/wxbot/memories/18805451417@chatroom")).status_code, 401)
        self.assertEqual((await self.api.post("/api/wxbot/memories/18805451417@chatroom", json={"action": "clear_pending"})).status_code, 401)
        self.assertEqual((await self.api.post("/api/wxbot/memories", json={"room_id": "18805451417@chatroom", "action": "clear_pending"})).status_code, 401)

        # 2. GET /api/wxbot/memories (summary list)
        r_list = await self.api.get("/api/wxbot/memories", headers=AUTH_HEADER)
        self.assertEqual(r_list.status_code, 200)
        self.assertTrue(r_list.json()["wxbot_online"])
        self.assertEqual(len(r_list.json()["memories"]), 1)
        self.assertEqual(captured[-1][3], f"Bearer {BOT_TOKEN}")

        # 3. GET /api/wxbot/memories/{room_id}?include_pending=1
        r_one = await self.api.get("/api/wxbot/memories/18805451417@chatroom?include_pending=1", headers=AUTH_HEADER)
        self.assertEqual(r_one.status_code, 200)
        self.assertEqual(r_one.json()["memory"]["pending_summary_lines"], ["Alice: 周六吃火锅吗", "Bob: 可以"])
        self.assertEqual(captured[-1][2].get("include_pending"), "1")

        # 4. GET /api/wxbot/memories?room_id=...&include_pending=1
        r_one_q = await self.api.get("/api/wxbot/memories?room_id=18805451417@chatroom&include_pending=1", headers=AUTH_HEADER)
        self.assertEqual(r_one_q.status_code, 200)
        self.assertEqual(r_one_q.json()["memory"]["room_id"], "18805451417@chatroom")

        # 5. POST /api/wxbot/memories/{room_id} & POST /api/wxbot/memories (body room_id)
        r_post1 = await self.api.post(
            "/api/wxbot/memories/18805451417@chatroom",
            headers=AUTH_HEADER,
            json={"action": "add_rule", "rule_text": "吹水积极回复"},
        )
        self.assertEqual(r_post1.status_code, 200)
        self.assertIn("吹水积极回复", r_post1.json()["memory"]["persistent_rules"])

        r_post2 = await self.api.post(
            "/api/wxbot/memories",
            headers=AUTH_HEADER,
            json={"room_id": "18805451417@chatroom", "action": "clear_pending"},
        )
        self.assertEqual(r_post2.status_code, 200)

        # 6. Validation: missing room_id & Windows 400 passthrough
        r_missing = await self.api.post("/api/wxbot/memories", headers=AUTH_HEADER, json={"action": "clear_pending"})
        self.assertEqual(r_missing.status_code, 400)

        r_bad = await self.api.post(
            "/api/wxbot/memories/18805451417@chatroom",
            headers=AUTH_HEADER,
            json={"action": "bad_action"},
        )
        self.assertEqual(r_bad.status_code, 400)
        self.assertIn("invalid action", r_bad.json()["detail"])

        # 7. Offline fallback (list -> 200 offline, detail/post -> 503)
        def offline(_req):
            raise httpx.ConnectError("offline")

        self.mock_bot(offline)
        r_list_off = await self.api.get("/api/wxbot/memories", headers=AUTH_HEADER)
        self.assertEqual(r_list_off.status_code, 200)
        self.assertFalse(r_list_off.json()["wxbot_online"])
        self.assertEqual(r_list_off.json()["memories"], [])

        r_one_off = await self.api.get("/api/wxbot/memories/18805451417@chatroom", headers=AUTH_HEADER)
        self.assertEqual(r_one_off.status_code, 503)

        r_post_off = await self.api.post(
            "/api/wxbot/memories/18805451417@chatroom",
            headers=AUTH_HEADER,
            json={"action": "clear_all"},
        )
        self.assertEqual(r_post_off.status_code, 503)

    async def test_style_card_id_sync_and_clear_imitation(self):
        captured = []

        def handler(request: httpx.Request):
            captured.append((request.url.path, json.loads(request.content)))
            return httpx.Response(200, json={"ok": True})

        self.mock_bot(handler)

        # Default includes style_card_id: ""
        init_pull = (await self.api.get("/api/chat-configs", headers=AUTH_HEADER)).json()
        self.assertEqual(init_pull["defaults"]["style_card_id"], "")

        # 1. WeChat /你是yc write-back sends both style_card_id & style_card (no push loop)
        r_cmd = await self.api.post(
            "/api/chat-configs",
            headers=AUTH_HEADER,
            json={
                "room_id": "18805451417@chatroom",
                "source": "wechat_cmd",
                "style_card_id": "yc",
                "style_card": "YC 语气特征正文",
            },
        )
        self.assertEqual(r_cmd.status_code, 200)
        self.assertEqual(captured, [])
        pulled = (await self.api.get("/api/chat-configs", headers=AUTH_HEADER)).json()
        room = pulled["chats"]["18805451417@chatroom"]
        self.assertEqual(room["style_card_id"], "yc")
        self.assertEqual(room["style_card"], "YC 语气特征正文")

        # 2. Pi pushes style_card_id: "billy" while omitting style_card -> wxbot auto-fills
        r_switch = await self.api.post(
            "/api/chat-configs",
            headers=AUTH_HEADER,
            json={
                "room_id": "18805451417@chatroom",
                "source": "web_ui",
                "style_card_id": "billy",
            },
        )
        self.assertEqual(r_switch.status_code, 200)
        self.assertTrue(r_switch.json()["pushed"])
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0][0], "/chat-configs")
        self.assertEqual(captured[0][1]["style_card_id"], "billy")
        self.assertNotIn("style_card", captured[0][1])
        # Stale YC text was cleared locally when switching preset ID without custom text
        self.assertEqual(r_switch.json()["effective_config"]["style_card_id"], "billy")
        self.assertEqual(r_switch.json()["effective_config"]["style_card"], "")

        # 3. Pi clears imitation mode via style_card_id: ""
        r_clear = await self.api.post(
            "/api/chat-configs",
            headers=AUTH_HEADER,
            json={
                "room_id": "18805451417@chatroom",
                "source": "web_ui",
                "style_card_id": "",
            },
        )
        self.assertEqual(r_clear.status_code, 200)
        self.assertEqual(captured[-1][1]["style_card_id"], "")
        self.assertEqual(r_clear.json()["effective_config"]["style_card_id"], "")
        self.assertEqual(r_clear.json()["effective_config"]["style_card"], "")

        # 4. Invalid style_card_id rejected with 400
        for bad in (123, "x" * 81):
            r_bad = await self.api.post(
                "/api/chat-configs",
                headers=AUTH_HEADER,
                json={"room_id": "18805451417@chatroom", "style_card_id": bad},
            )
            self.assertEqual(r_bad.status_code, 400)

    async def test_style_cards_proxy_endpoints_auth_get_post_and_errors(self):
        captured = []

        def handler(request: httpx.Request):
            body = json.loads(request.content) if request.content else None
            captured.append((request.method, request.url.path, dict(request.url.params), request.headers.get("authorization"), body))

            if request.method == "GET" and request.url.path == "/style-cards":
                card = {
                    "id": "yc",
                    "name": "YC",
                    "aliases": ["yc", "宇哥"],
                    "description": "YC 默认画像卡",
                    "source_profile_id": "prof_yc",
                    "style_card_text": "简短吐槽风",
                    "has_json": True,
                    "updated_at": "2026-12-18T11:00:00Z",
                }
                if request.url.params.get("include_json") == "1":
                    card["style_card_json"] = {"tone": "witty"}
                return httpx.Response(200, json={"ok": True, "cards": [card]})

            if request.method == "GET" and request.url.path == "/style-cards/yc":
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "card": {
                            "id": "yc",
                            "name": "YC",
                            "aliases": ["yc"],
                            "description": "YC 默认画像卡",
                            "style_card_text": "简短吐槽风",
                            "style_card_json": {"tone": "witty"},
                        },
                    },
                )

            if request.method == "GET" and request.url.path == "/style-cards/missing":
                return httpx.Response(404, json={"ok": False, "error": "style card not found"})

            if request.method == "POST" and request.url.path in ("/style-cards", "/style-cards/yc_early"):
                if body and body.get("action") == "bad":
                    return httpx.Response(400, json={"ok": False, "error": "unsupported action"})
                if body and body.get("action") == "delete":
                    return httpx.Response(200, json={"ok": True, "deleted": body.get("id") or "yc_early"})
                return httpx.Response(200, json={"ok": True, "card": {"id": body.get("id") or "yc_early", "name": body.get("name", "")}})

            return httpx.Response(404)

        self.mock_bot(handler)

        # 1. Auth guard
        self.assertEqual((await self.api.get("/api/wxbot/style-cards")).status_code, 401)
        self.assertEqual((await self.api.get("/api/wxbot/style-cards/yc")).status_code, 401)
        self.assertEqual((await self.api.post("/api/wxbot/style-cards", json={"action": "upsert", "id": "yc"})).status_code, 401)
        self.assertEqual((await self.api.post("/api/wxbot/style-cards/yc", json={"action": "delete"})).status_code, 401)

        # 2. GET /api/wxbot/style-cards & ?include_json=1
        r_list = await self.api.get("/api/wxbot/style-cards?include_json=1", headers=AUTH_HEADER)
        self.assertEqual(r_list.status_code, 200)
        self.assertTrue(r_list.json()["wxbot_online"])
        self.assertEqual(r_list.json()["cards"][0]["style_card_json"], {"tone": "witty"})
        self.assertEqual(captured[-1][2].get("include_json"), "1")
        self.assertEqual(captured[-1][3], f"Bearer {BOT_TOKEN}")

        # 3. GET /api/wxbot/style-cards/{card_id} (200 & 404)
        r_one = await self.api.get("/api/wxbot/style-cards/yc", headers=AUTH_HEADER)
        self.assertEqual(r_one.status_code, 200)
        self.assertEqual(r_one.json()["card"]["style_card_text"], "简短吐槽风")

        r_404 = await self.api.get("/api/wxbot/style-cards/missing", headers=AUTH_HEADER)
        self.assertEqual(r_404.status_code, 404)

        # 4. POST /api/wxbot/style-cards (upsert via body) & POST /api/wxbot/style-cards/{card_id} (delete + 400)
        r_up = await self.api.post(
            "/api/wxbot/style-cards",
            headers=AUTH_HEADER,
            json={"action": "upsert", "id": "yc_early", "name": "YC Early", "style_card_text": "早期风格"},
        )
        self.assertEqual(r_up.status_code, 200)
        self.assertEqual(r_up.json()["card"]["id"], "yc_early")

        r_del = await self.api.post(
            "/api/wxbot/style-cards/yc_early",
            headers=AUTH_HEADER,
            json={"action": "delete", "id": "yc_early"},
        )
        self.assertEqual(r_del.status_code, 200)
        self.assertEqual(r_del.json()["deleted"], "yc_early")

        r_bad = await self.api.post(
            "/api/wxbot/style-cards/yc_early",
            headers=AUTH_HEADER,
            json={"action": "bad"},
        )
        self.assertEqual(r_bad.status_code, 400)

        # 5. Offline fallback (list -> 200 offline, detail/post -> 503)
        def offline(_req):
            raise httpx.ConnectError("offline")

        self.mock_bot(offline)
        r_off_list = await self.api.get("/api/wxbot/style-cards", headers=AUTH_HEADER)
        self.assertEqual(r_off_list.status_code, 200)
        self.assertFalse(r_off_list.json()["wxbot_online"])
        self.assertEqual(r_off_list.json()["cards"], [])

        self.assertEqual((await self.api.get("/api/wxbot/style-cards/yc", headers=AUTH_HEADER)).status_code, 503)
        self.assertEqual(
            (await self.api.post("/api/wxbot/style-cards", headers=AUTH_HEADER, json={"action": "delete", "id": "yc"})).status_code,
            503,
        )


if __name__ == "__main__":
    unittest.main()
