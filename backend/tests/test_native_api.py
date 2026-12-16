"""Offline tests for Native Header-Token Auth & Server-Driven Stealth Template Descriptors."""
from pathlib import Path
import tempfile
import unittest

import httpx
from fastapi import FastAPI
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from backend.app import database
from backend.app.models import ActivationCode, Service, User
from backend.app.routers import auth, native, services
from backend.app.security import hash_password


class NativeApiTests(unittest.IsolatedAsyncioTestCase):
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

        with self.session() as db:
            db.add_all(
                [
                    User(
                        username="admin",
                        password_hash=hash_password("secret123"),
                        role="admin",
                        user_tag="管理员",
                    ),
                    User(
                        username="guest1",
                        password_hash=hash_password("pass1234"),
                        role="user",
                        user_tag="普通",
                    ),
                    Service(
                        slug="pi-status-note",
                        name="公告与便签",
                        description="notes",
                        icon="📋",
                        tier="6+",
                        target_url="/apps/pi-status-note",
                        status="active",
                        is_enabled=True,
                        sort_order=1,
                    ),
                    Service(
                        slug="novel-reader",
                        name="本地小说阅读",
                        description="reader",
                        icon="📖",
                        tier="18+",
                        target_url="/apps/novel-reader",
                        status="active",
                        is_enabled=True,
                        sort_order=2,
                    ),
                    Service(
                        slug="story-studio",
                        name="小说创作工坊",
                        description="studio",
                        icon="✍️",
                        tier="18+",
                        target_url="/apps/story-studio",
                        status="active",
                        is_enabled=True,
                        sort_order=1,
                    ),
                    ActivationCode(
                        code="UNLOCK-18-TEST",
                        description="test",
                        grant_tier="18+",
                        max_uses=-1,
                        is_active=True,
                    ),
                ]
            )
            db.commit()

        def test_db():
            with self.session() as db:
                yield db

        self.app = FastAPI()
        self.app.include_router(auth.router)
        self.app.include_router(services.router)
        self.app.include_router(native.router)
        self.app.dependency_overrides[database.get_db] = test_db
        self.api = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://portal.test",
        )

    async def asyncTearDown(self):
        await self.api.aclose()

    async def test_stealth_404_before_activation(self):
        # Public service descriptor works
        r_pub = await self.api.get("/api/native/descriptor/pi-status-note")
        self.assertEqual(r_pub.status_code, 200)
        self.assertEqual(r_pub.json()["template"], "board_list")

        # Hidden service returns identical 404 as non-existent service
        r_hidden = await self.api.get("/api/native/descriptor/novel-reader")
        r_missing = await self.api.get("/api/native/descriptor/does-not-exist")
        self.assertEqual(r_hidden.status_code, 404)
        self.assertEqual(r_missing.status_code, 404)
        self.assertEqual(r_hidden.json(), r_missing.json())

        # Admin schema returns 404 for unauthenticated callers
        r_admin = await self.api.get("/api/native/admin-schema")
        self.assertEqual(r_admin.status_code, 404)

    async def test_native_guest_activation_via_header_token(self):
        r_act = await self.api.post(
            "/api/auth/activate",
            headers={"X-Portal-Client": "native"},
            json={"code": "UNLOCK-18-TEST"},
        )
        self.assertEqual(r_act.status_code, 200)
        guest_token = r_act.json()["guest_token"]
        self.assertTrue(bool(guest_token))

        # Use a fresh client with ZERO cookies, passing ONLY X-Guest-Token header
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://portal.test",
        ) as fresh:
            r_desc = await fresh.get(
                "/api/native/descriptor/novel-reader",
                headers={"X-Guest-Token": guest_token},
            )
            self.assertEqual(r_desc.status_code, 200)
            body = r_desc.json()
            self.assertEqual(body["template"], "doc_tree_reader")
            self.assertEqual(body["endpoints"]["tree"], "/api/reader/tree")

            # Still cannot access admin schema
            self.assertEqual(
                (
                    await fresh.get(
                        "/api/native/admin-schema",
                        headers={"X-Guest-Token": guest_token},
                    )
                ).status_code,
                404,
            )

    async def test_native_admin_bearer_token_auth(self):
        # Web client (without X-Portal-Client: native) does NOT receive session_token in body
        r_web = await self.api.post(
            "/api/auth/login",
            json={"username": "admin", "password": "secret123"},
        )
        self.assertEqual(r_web.status_code, 200)
        self.assertIsNone(r_web.json().get("session_token"))

        # Native client DOES receive session_token
        r_native = await self.api.post(
            "/api/auth/login",
            headers={"X-Portal-Client": "native"},
            json={"username": "admin", "password": "secret123"},
        )
        self.assertEqual(r_native.status_code, 200)
        token = r_native.json()["session_token"]
        self.assertTrue(bool(token))

        # Fresh client with ONLY Authorization: Bearer <token>
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://portal.test",
        ) as fresh:
            headers = {"Authorization": f"Bearer {token}"}
            r_me = await fresh.get("/api/auth/me", headers=headers)
            self.assertEqual(r_me.status_code, 200)
            self.assertEqual(r_me.json()["role"], "admin")

            r_schema = await fresh.get("/api/native/admin-schema", headers=headers)
            self.assertEqual(r_schema.status_code, 200)
            self.assertIn("tiers", r_schema.json())

            r_studio = await fresh.get(
                "/api/native/descriptor/story-studio", headers=headers
            )
            self.assertEqual(r_studio.status_code, 200)
            self.assertEqual(r_studio.json()["template"], "stream_workspace")
            self.assertEqual(len(r_studio.json()["config"]["modes"]), 3)

    async def test_all_remaining_app_descriptors_mapped(self):
        expected_templates = {
            "mac-ai-assistant": ("local_llm_chat", "6+"),
            "smart-home-hub": ("iot_hub", "6+"),
            "mac-video-transcode": ("job_queue_worker", "12+"),
            "gitea-git": ("git_mirror_console", "12+"),
            "vaultwarden": ("vault_console", "15+"),
            "wireguard-panel": ("tunnel_proxy_console", "15+"),
            "pi-power-console": ("power_console", "15+"),
            "wxbot-scheduler": ("wxbot_scheduler", "15+"),
            "midnight-cinema": ("video_library", "18+"),
            "secret-archive": ("file_vault", "18+"),
        }
        with self.session() as db:
            for idx, (slug, (_, tier)) in enumerate(expected_templates.items(), start=10):
                db.add(
                    Service(
                        slug=slug,
                        name=slug,
                        description=slug,
                        icon="🔧",
                        tier=tier,
                        target_url=f"/apps/{slug}",
                        status="active",
                        is_enabled=True,
                        sort_order=idx,
                    )
                )
            db.commit()

        # Unauthenticated caller gets Stealth 404 for elevated services
        for slug in ("vaultwarden", "wireguard-panel", "midnight-cinema", "secret-archive"):
            r_unauth = await self.api.get(f"/api/native/descriptor/{slug}")
            self.assertEqual(r_unauth.status_code, 404)

        # Admin gets all 9 native descriptors
        r_login = await self.api.post(
            "/api/auth/login",
            headers={"X-Portal-Client": "native"},
            json={"username": "admin", "password": "secret123"},
        )
        token = r_login.json()["session_token"]
        headers = {"Authorization": f"Bearer {token}"}
        for slug, (tpl, _) in expected_templates.items():
            resp = await self.api.get(f"/api/native/descriptor/{slug}", headers=headers)
            self.assertEqual(resp.status_code, 200, msg=slug)
            body = resp.json()
            self.assertEqual(body["template"], tpl, msg=slug)
            self.assertTrue(len(body["endpoints"]) >= 3, msg=slug)


if __name__ == "__main__":
    unittest.main()
