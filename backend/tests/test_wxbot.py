"""Unit and integration tests for Windows WeChat Bot (wxbot) proxy API."""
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
from backend.app.models import User
from backend.app.routers import wxbot
from backend.app.security import create_signed_token
from backend.app.services import wxbot as wxbot_service

BOT_TOKEN = "test-wxbot-secret"
AUTH_HEADER = {"Authorization": f"Bearer {BOT_TOKEN}"}


class WxBotProxyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db_path = Path(folder.name) / "dashboard.db"
        self.engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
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

    async def test_auth_requires_admin_or_bot_token(self):
        self.mock_bot(lambda _req: httpx.Response(200, json={"enabled": True, "game_mode": False}))

        for headers in ({}, {"Authorization": "Bearer wrong"}):
            res = await self.api.get("/api/wxbot/status", headers=headers)
            self.assertEqual(res.status_code, 401)
            res = await self.api.post("/api/wxbot/toggle", headers=headers, json={"enabled": False})
            self.assertEqual(res.status_code, 401)

        # Valid BOT_API_TOKEN succeeds
        res = await self.api.get("/api/wxbot/status", headers=AUTH_HEADER)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"online": True, "enabled": True, "game_mode": False})

        # Valid admin session succeeds
        with self.session() as db:
            admin = User(username="admin", password_hash="unused", role="admin")
            db.add(admin)
            db.commit()
            self.api.cookies.set(config.SESSION_COOKIE_NAME, create_signed_token({"user_id": admin.id}))

        res = await self.api.get("/api/wxbot/status")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["online"])

    async def test_status_passthrough_and_offline_fallback(self):
        seen_auth = []

        def handler(request: httpx.Request):
            seen_auth.append(request.headers.get("authorization"))
            return httpx.Response(200, json={"enabled": False, "game_mode": True})

        self.mock_bot(handler)
        res = await self.api.get("/api/wxbot/status", headers=AUTH_HEADER)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"online": True, "enabled": False, "game_mode": True})
        self.assertEqual(seen_auth, [f"Bearer {BOT_TOKEN}"])

        # Connection refused -> {"online": false}
        def refused(_request):
            raise httpx.ConnectError("connection refused")

        self.mock_bot(refused)
        res = await self.api.get("/api/wxbot/status", headers=AUTH_HEADER)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"online": False})

        # Timeout -> {"online": false}
        async def hang(_request):
            await asyncio.Event().wait()

        self.mock_bot(hang)
        with patch.object(wxbot_service, "WXBOT_TIMEOUT_SECONDS", 0.05):
            res = await self.api.get("/api/wxbot/status", headers=AUTH_HEADER)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"online": False})

    async def test_toggle_forwards_control_and_handles_offline(self):
        captured = []

        def handler(request: httpx.Request):
            captured.append((request.url.path, request.headers.get("authorization"), json.loads(request.content)))
            return httpx.Response(200, json={"enabled": False, "game_mode": False})

        self.mock_bot(handler)
        res = await self.api.post("/api/wxbot/toggle", headers=AUTH_HEADER, json={"enabled": False})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"online": True, "enabled": False, "game_mode": False})
        self.assertEqual(captured, [("/control", f"Bearer {BOT_TOKEN}", {"enabled": False})])

        # Offline returns 503
        def refused(_request):
            raise httpx.ConnectError("refused")

        self.mock_bot(refused)
        res = await self.api.post("/api/wxbot/toggle", headers=AUTH_HEADER, json={"enabled": True})
        self.assertEqual(res.status_code, 503)
