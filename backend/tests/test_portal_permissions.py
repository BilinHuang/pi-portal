"""Offline integration tests for Pi Portal authentication, Stealth 404 RBAC,
and application/API permission boundaries.

Covers:
1. Five identities: anonymous, regular user, other-grant user (18+ only),
   authorized user (9+ / family-recipes), and admin.
2. Four surfaces: service list visibility, HTML/redirect pages, app business APIs
   (including native descriptors), and admin operations.
3. Browser Cookie vs. Native Bearer / X-Session-Token / X-Guest-Token,
   expired/tampered/unknown-user tokens, logout, and permission/role/status revocation.
4. Stealth 404 parity and zero restricted-data leakage in responses.
5. Distinct real auth boundaries: public endpoints, public-read/auth-write notes,
   Notification Hub (NOTIFY_API_KEY), and WxBot/Tasks (BOT_API_TOKEN).
"""
from __future__ import annotations

import importlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import HTTPException as StarletteHTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from backend.app import config, database, security
from backend.app.apps.registry import APP_REGISTRY_BY_SLUG
from backend.app.models import ActivationCode, PermissionGrant, Service, User
from backend.app.routers import admin, auth, native, notes, notify, services, tasks, widgets, wxbot
from backend.app.security import create_signed_token, hash_password

family_recipes_module = importlib.import_module("backend.app.apps.family_recipes.router")
vaultwarden_module = importlib.import_module("backend.app.apps.vaultwarden.router")


STEALTH_NOT_FOUND_HTML = (
    "<!DOCTYPE html><html><head><title>404 Not Found</title></head>"
    "<body><h1>404</h1><p>The requested URL was not found on this server.</p></body></html>"
)

TEST_SECRET_KEY = "test-portal-permissions-secret-key-0123456789abcdef"
TEST_NOTIFY_KEY = "test-notify-api-key-only"
TEST_BOT_TOKEN = "test-bot-api-token-only"

RESTRICTED_MARKERS = (
    "family-recipes",
    "家庭菜谱",
    "香煎鸡胸",
    "电饭煲香菇",
    "vaultwarden",
    "密码金库",
    "midnight-cinema",
    "私人影院",
    "secret_recipe_sentinel",
)


class _DummyTaskScheduler:
    """In-memory stand-in for APScheduler so tests never touch real background jobs."""

    def register_task(self, task) -> None:
        return None

    def cancel_task(self, task_id: int) -> None:
        return None

    def get_next_run_time(self, task_id: int):
        return None


class PortalPermissionsMatrixTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        tmp_path = Path(self.tmp_dir.name)

        # Isolated SQLite WAL database
        db_path = tmp_path / "dashboard.db"
        self.engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False},
        )
        self.addCleanup(self.engine.dispose)
        event.listen(self.engine, "connect", database._set_sqlite_pragma)
        database.Base.metadata.create_all(self.engine)
        self.session_factory = sessionmaker(bind=self.engine)

        # Isolate all file-backed state, secrets, and external API tokens before any requests
        recipes_dir = tmp_path / "family_recipes"
        vault_dir = tmp_path / "vaultwarden"
        patches = [
            patch.object(config, "DATA_DIR", tmp_path),
            patch.object(config, "SECRET_KEY", TEST_SECRET_KEY),
            patch.object(security, "SECRET_KEY", TEST_SECRET_KEY),
            patch.object(config, "NOTIFY_API_KEY", TEST_NOTIFY_KEY),
            patch.object(config, "NOTIFY_ROUTES", {"info": ["bark"], "warning": ["bark"], "critical": ["bark"]}),
            patch.object(config, "BARK_BASE_URL", "https://bark.test"),
            patch.object(config, "BARK_DEVICE_KEY", "fake-bark-device-key"),
            patch.object(config, "WXPUSHER_APP_TOKEN", ""),
            patch.object(config, "WXPUSHER_UID", ""),
            patch.object(config, "WECOM_CORP_ID", ""),
            patch.object(config, "WIN_WX_RELAY_URL", ""),
            patch.object(config, "WIN_BOT_URL", "https://wxbot.test"),
            patch.object(config, "BOT_API_TOKEN", TEST_BOT_TOKEN),
            patch.object(family_recipes_module, "APP_DATA_DIR", recipes_dir),
            patch.object(family_recipes_module, "LEGACY_STORE_FILE", recipes_dir / "store.json"),
            patch.object(family_recipes_module, "RECIPES_DB", recipes_dir / "recipes.db"),
            patch.object(vaultwarden_module, "APP_DATA_DIR", vault_dir),
            patch.object(vaultwarden_module, "STATE_FILE", vault_dir / "state.json"),
            patch.object(
                vaultwarden_module,
                "_probe_vaultwarden",
                return_value={"online": True, "status_code": 200, "error": None},
            ),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

        # Reset auth in-memory sliding-window rate limiter between tests
        auth._auth_limiter._buckets.clear()

        # Verify target restricted apps exist in APP_REGISTRY
        self.assertIn("family-recipes", APP_REGISTRY_BY_SLUG)
        self.assertIn("vaultwarden", APP_REGISTRY_BY_SLUG)
        self.assertIn("midnight-cinema", APP_REGISTRY_BY_SLUG)

        # Seed users, services, grants, and activation codes
        with self.session_factory() as db:
            self.admin_user = User(
                username="admin_test",
                password_hash=hash_password("admin-pass-123"),
                role="admin",
                user_tag="管理员",
            )
            self.regular_user = User(
                username="regular_user",
                password_hash=hash_password("regular-pass-123"),
                role="user",
                user_tag="普通",
            )
            self.other_grant_user = User(
                username="other_grant_user",
                password_hash=hash_password("other-pass-123"),
                role="user",
                user_tag="普通",
            )
            self.authorized_user = User(
                username="recipes_user",
                password_hash=hash_password("recipes-pass-123"),
                role="user",
                user_tag="高中",
            )
            self.vault_user = User(
                username="vault_user",
                password_hash=hash_password("vault-pass-123"),
                role="user",
                user_tag="家人",
            )
            db.add_all(
                [
                    self.admin_user,
                    self.regular_user,
                    self.other_grant_user,
                    self.authorized_user,
                    self.vault_user,
                ]
            )
            db.flush()

            # other_grant_user: ONLY granted 18+ (midnight-cinema), NOT 9+ (family-recipes)
            # authorized_user: granted 9+ (family-recipes)
            # vault_user: granted 15+ (vaultwarden), NOT 9+ (family-recipes)
            db.add_all(
                [
                    PermissionGrant(
                        user_id=self.other_grant_user.id,
                        unlocked_tier="18+",
                        source_code="SEED-18-ONLY",
                    ),
                    PermissionGrant(
                        user_id=self.authorized_user.id,
                        unlocked_tier="9+",
                        source_code="SEED-9-ONLY",
                    ),
                    PermissionGrant(
                        user_id=self.vault_user.id,
                        unlocked_tier="15+",
                        source_code="SEED-15-ONLY",
                    ),
                ]
            )

            # Seed public baseline (6+) and registered restricted apps (9+, 15+, 18+)
            recipes_spec = APP_REGISTRY_BY_SLUG["family-recipes"].to_seed_dict()
            vault_spec = APP_REGISTRY_BY_SLUG["vaultwarden"].to_seed_dict()
            cinema_spec = APP_REGISTRY_BY_SLUG["midnight-cinema"].to_seed_dict()

            self.public_service = Service(
                slug="pi-status-note",
                name="公告与便签",
                description="公共便签",
                icon="📋",
                tier="6+",
                target_url="/apps/pi-status-note",
                open_in_new_tab=False,
                status="active",
                is_enabled=True,
                sort_order=1,
            )
            self.recipes_service = Service(**recipes_spec, is_enabled=True)
            self.vault_service = Service(**vault_spec, is_enabled=True)
            self.cinema_service = Service(**cinema_spec, is_enabled=True)
            db.add_all(
                [
                    self.public_service,
                    self.recipes_service,
                    self.vault_service,
                    self.cinema_service,
                ]
            )
            db.add(
                ActivationCode(
                    code="UNLOCK-RECIPES-9",
                    description="Unlock 9+ family recipes",
                    grant_service_slug="family-recipes",
                    max_uses=-1,
                    is_active=True,
                )
            )
            db.commit()

            self.user_ids = {
                "admin": self.admin_user.id,
                "regular": self.regular_user.id,
                "other_grant": self.other_grant_user.id,
                "authorized": self.authorized_user.id,
                "vault": self.vault_user.id,
            }
            self.service_ids = {
                "family-recipes": self.recipes_service.id,
                "vaultwarden": self.vault_service.id,
                "midnight-cinema": self.cinema_service.id,
                "pi-status-note": self.public_service.id,
            }

        # Build isolated FastAPI app mirroring main.py's Stealth 404 handler without importing main.py
        self.app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        for router_obj in (
            auth.router,
            services.router,
            native.router,
            admin.router,
            notes.router,
            notify.router,
            tasks.router,
            wxbot.router,
            widgets.router,
            family_recipes_module.router,
            vaultwarden_module.router,
        ):
            self.app.include_router(router_obj)

        @self.app.exception_handler(404)
        @self.app.exception_handler(StarletteHTTPException)
        async def _stealth_http_exception_handler(
            request: Request, exc: StarletteHTTPException
        ):
            if exc.status_code == 404:
                accept = request.headers.get("accept", "")
                if "application/json" in accept or request.url.path.startswith("/api/"):
                    return JSONResponse(status_code=404, content={"detail": "Not Found"})
                return HTMLResponse(content=STEALTH_NOT_FOUND_HTML, status_code=404)
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

        @self.app.get("/{full_path:path}", include_in_schema=False)
        def _catch_all_404(request: Request, full_path: str):
            accept = request.headers.get("accept", "")
            if "application/json" in accept or full_path.startswith("api/"):
                return JSONResponse(status_code=404, content={"detail": "Not Found"})
            return HTMLResponse(content=STEALTH_NOT_FOUND_HTML, status_code=404)

        def override_db():
            with self.session_factory() as db:
                yield db

        async def mock_notify_http():
            def handler(request: httpx.Request) -> httpx.Response:
                return httpx.Response(200, json={"code": 200, "message": "success"})

            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                yield client

        async def mock_wxbot_http():
            def handler(request: httpx.Request) -> httpx.Response:
                if request.url.path.endswith("/status"):
                    return httpx.Response(200, json={"enabled": True, "game_mode": False})
                return httpx.Response(200, json={"enabled": False})

            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                yield client

        self.app.dependency_overrides[database.get_db] = override_db
        self.app.dependency_overrides[notify.get_http_client] = mock_notify_http
        self.app.dependency_overrides[wxbot.get_http_client] = mock_wxbot_http
        self.app.dependency_overrides[tasks.get_task_scheduler] = lambda: _DummyTaskScheduler()

        self.clients: list[httpx.AsyncClient] = []

    async def asyncTearDown(self):
        for client in self.clients:
            await client.aclose()

    def _new_client(self) -> httpx.AsyncClient:
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://portal.test",
            follow_redirects=False,
        )
        self.clients.append(client)
        return client

    async def _login_cookie_client(self, username: str, password: str) -> httpx.AsyncClient:
        client = self._new_client()
        resp = await client.post(
            "/api/auth/login",
            json={"username": username, "password": password},
        )
        self.assertEqual(resp.status_code, 200, msg=f"cookie login failed for {username}: {resp.text}")
        self.assertIsNone(resp.json().get("session_token"))
        self.assertIn(config.SESSION_COOKIE_NAME, client.cookies)
        return client

    async def _login_native_bearer(self, username: str, password: str) -> str:
        client = self._new_client()
        resp = await client.post(
            "/api/auth/login",
            headers={"X-Portal-Client": "native"},
            json={"username": username, "password": password},
        )
        self.assertEqual(resp.status_code, 200, msg=f"native login failed for {username}: {resp.text}")
        token = resp.json().get("session_token")
        self.assertTrue(bool(token))
        return token

    @staticmethod
    def _visible_slugs(services_payload: dict) -> set[str]:
        return {
            svc["slug"]
            for group in services_payload.get("groups", [])
            for svc in group.get("services", [])
        }

    def _assert_no_restricted_leak(self, text: str, *, context: str) -> None:
        lower = text.lower()
        for marker in RESTRICTED_MARKERS:
            self.assertNotIn(
                marker.lower(),
                lower,
                msg=f"Restricted marker {marker!r} leaked in {context}: {text[:300]}",
            )

    async def test_five_identity_permission_matrix_cookie_and_bearer(self):
        """Verify list visibility, pages, business APIs, and admin actions across all 5 identities."""
        # Baseline non-existent responses for Stealth 404 parity checks
        probe = self._new_client()
        missing_html = await probe.get("/apps/__nonexistent_service__")
        missing_api = await probe.get("/api/native/descriptor/__nonexistent_service__")
        self.assertEqual(missing_html.status_code, 404)
        self.assertEqual(missing_api.status_code, 404)
        self.assertEqual(missing_api.json(), {"detail": "Not Found"})

        # Seed a recognizable sentinel recipe using admin so we can also prove no data leaks
        admin_cookie = await self._login_cookie_client("admin_test", "admin-pass-123")
        seed_recipe = await admin_cookie.post(
            "/api/recipes",
            json={"title": "secret_recipe_sentinel", "cookware": "平底锅", "prep_minutes": 10},
        )
        self.assertEqual(seed_recipe.status_code, 200)

        identities = [
            ("anonymous", None, None, False, False, False),
            ("regular", "regular_user", "regular-pass-123", False, False, False),
            ("other_grant", "other_grant_user", "other-pass-123", False, True, False),
            ("authorized", "recipes_user", "recipes-pass-123", True, False, False),
            ("admin", "admin_test", "admin-pass-123", True, True, True),
        ]

        for label, username, password, can_recipes, can_cinema, can_admin in identities:
            modes = [("anonymous", self._new_client(), {})] if username is None else [
                ("cookie", await self._login_cookie_client(username, password), {}),
                (
                    "bearer",
                    self._new_client(),
                    {"Authorization": f"Bearer {await self._login_native_bearer(username, password)}"},
                ),
            ]
            for auth_mode, client, headers in modes:
                ctx = f"{label}/{auth_mode}"

                # 1. Service list visibility (/api/services)
                r_list = await client.get("/api/services", headers=headers)
                self.assertEqual(r_list.status_code, 200, msg=ctx)
                slugs = self._visible_slugs(r_list.json())
                self.assertIn("pi-status-note", slugs, msg=ctx)
                if can_recipes:
                    self.assertIn("family-recipes", slugs, msg=ctx)
                else:
                    self.assertNotIn("family-recipes", slugs, msg=ctx)
                    self.assertNotIn("family-recipes", r_list.text, msg=ctx)
                    self.assertNotIn("家庭菜谱", r_list.text, msg=ctx)
                if can_cinema:
                    self.assertIn("midnight-cinema", slugs, msg=ctx)
                else:
                    self.assertNotIn("midnight-cinema", slugs, msg=ctx)

                # 2. App page & launch gate (/apps/family-recipes, /go/family-recipes)
                r_page = await client.get("/apps/family-recipes", headers=headers)
                r_launch = await client.get("/go/family-recipes", headers=headers)
                r_launch_api = await client.get("/api/services/launch/family-recipes", headers=headers)
                if can_recipes:
                    self.assertEqual(r_page.status_code, 200, msg=ctx)
                    self.assertIn("家庭菜谱", r_page.text, msg=ctx)
                    self.assertEqual(r_launch.status_code, 307, msg=ctx)
                    self.assertEqual(r_launch.headers.get("location"), "/apps/family-recipes", msg=ctx)
                    self.assertEqual(r_launch_api.status_code, 307, msg=ctx)
                else:
                    self.assertEqual(r_page.status_code, 404, msg=ctx)
                    self.assertEqual(r_page.text, missing_html.text, msg=ctx)
                    self._assert_no_restricted_leak(r_page.text, context=f"{ctx}:page")
                    self.assertEqual(r_launch.status_code, 404, msg=ctx)
                    self.assertEqual(r_launch.text, missing_html.text, msg=ctx)
                    self.assertEqual(r_launch_api.status_code, 404, msg=ctx)
                    self.assertEqual(r_launch_api.json(), missing_api.json(), msg=ctx)

                # 3. Business API & native descriptor (/api/recipes/data, POST /api/recipes, /api/native/descriptor)
                r_data = await client.get("/api/recipes/data", headers=headers)
                r_create = await client.post(
                    "/api/recipes",
                    headers=headers,
                    json={"title": f"probe_{label}_{auth_mode}", "cookware": "烤箱", "prep_minutes": 15},
                )
                r_desc = await client.get("/api/native/descriptor/family-recipes", headers=headers)
                if can_recipes:
                    self.assertEqual(r_data.status_code, 200, msg=ctx)
                    self.assertIn("secret_recipe_sentinel", r_data.text, msg=ctx)
                    self.assertEqual(r_create.status_code, 200, msg=ctx)
                    created_id = r_create.json()["id"]
                    r_del = await client.delete(f"/api/recipes/{created_id}", headers=headers)
                    self.assertEqual(r_del.status_code, 200, msg=ctx)
                    self.assertEqual(r_desc.status_code, 200, msg=ctx)
                    self.assertEqual(r_desc.json()["template"], "recipes_board", msg=ctx)
                else:
                    for name, resp in (("data", r_data), ("create", r_create), ("descriptor", r_desc)):
                        self.assertEqual(resp.status_code, 404, msg=f"{ctx}:{name}")
                        self.assertEqual(resp.json(), missing_api.json(), msg=f"{ctx}:{name}")
                        self._assert_no_restricted_leak(resp.text, context=f"{ctx}:{name}")

                # 4. Admin operations (/api/admin/users, /api/admin/services, /api/native/admin-schema)
                r_admin_users = await client.get("/api/admin/users", headers=headers)
                r_admin_svcs = await client.get("/api/admin/services", headers=headers)
                r_admin_schema = await client.get("/api/native/admin-schema", headers=headers)
                if can_admin:
                    self.assertEqual(r_admin_users.status_code, 200, msg=ctx)
                    self.assertEqual(r_admin_svcs.status_code, 200, msg=ctx)
                    self.assertEqual(r_admin_schema.status_code, 200, msg=ctx)
                else:
                    for name, resp in (
                        ("admin_users", r_admin_users),
                        ("admin_svcs", r_admin_svcs),
                        ("admin_schema", r_admin_schema),
                    ):
                        self.assertEqual(resp.status_code, 404, msg=f"{ctx}:{name}")
                        self.assertEqual(resp.json(), missing_api.json(), msg=f"{ctx}:{name}")
                        self._assert_no_restricted_leak(resp.text, context=f"{ctx}:{name}")

    async def test_app_level_admin_guard_distinguishes_authorized_user_from_admin(self):
        """Vaultwarden (15+) allows authorized 15+ user to read state, but hides admin mutations behind 404."""
        vault_token = await self._login_native_bearer("vault_user", "vault-pass-123")
        admin_token = await self._login_native_bearer("admin_test", "admin-pass-123")
        vault_headers = {"Authorization": f"Bearer {vault_token}"}
        admin_headers = {"Authorization": f"Bearer {admin_token}"}

        client = self._new_client()
        # Authorized 15+ user can open page and read state, but cannot mutate hardening/config
        self.assertEqual((await client.get("/apps/vaultwarden", headers=vault_headers)).status_code, 200)
        r_state = await client.get("/api/vault/state", headers=vault_headers)
        self.assertEqual(r_state.status_code, 200)
        self.assertFalse(r_state.json()["is_admin"])

        hardening_payload = {
            "signups_disabled": True,
            "twofa_enabled": True,
            "cf_access_enabled": True,
            "offsite_backup_cron": True,
        }
        r_forbid = await client.put("/api/vault/hardening", headers=vault_headers, json=hardening_payload)
        self.assertEqual(r_forbid.status_code, 404)
        self.assertEqual(r_forbid.json(), {"detail": "Not Found"})

        # Admin can mutate hardening
        r_ok = await client.put("/api/vault/hardening", headers=admin_headers, json=hardening_payload)
        self.assertEqual(r_ok.status_code, 200)
        self.assertTrue(r_ok.json()["cf_access_enabled"])

    async def test_expired_tampered_and_invalid_tokens_rejected_for_cookie_and_headers(self):
        """Expired, tampered, malformed, and dangling-user tokens must downgrade to anonymous."""
        expired_admin = create_signed_token(
            {"user_id": self.user_ids["admin"], "username": "admin_test", "role": "admin"},
            max_age=-5,
        )
        valid_admin = create_signed_token(
            {"user_id": self.user_ids["admin"], "username": "admin_test", "role": "admin"},
            max_age=3600,
        )
        tampered_admin = valid_admin[:-1] + ("0" if valid_admin[-1] != "0" else "1")
        unknown_user_token = create_signed_token(
            {"user_id": 999999, "username": "ghost", "role": "admin"},
            max_age=3600,
        )
        expired_guest = create_signed_token({"guest_token": "expired-guest-tok"}, max_age=-5)

        bad_session_tokens = [
            ("expired", expired_admin),
            ("tampered", tampered_admin),
            ("malformed", "not-a-valid-token"),
            ("unknown_user", unknown_user_token),
        ]

        for kind, token in bad_session_tokens:
            # Test via Authorization: Bearer, X-Session-Token, and Browser Cookie
            for transport_kind in ("bearer", "x_session_token", "cookie"):
                client = self._new_client()
                headers = {}
                if transport_kind == "bearer":
                    headers["Authorization"] = f"Bearer {token}"
                elif transport_kind == "x_session_token":
                    headers["X-Session-Token"] = token
                else:
                    client.cookies.set(config.SESSION_COOKIE_NAME, token)

                ctx = f"{kind}/{transport_kind}"
                r_me = await client.get("/api/auth/me", headers=headers)
                self.assertEqual(r_me.status_code, 200, msg=ctx)
                self.assertFalse(r_me.json()["is_authenticated"], msg=ctx)
                self.assertEqual(r_me.json()["role"], "guest", msg=ctx)
                self.assertEqual(r_me.json()["unlocked_tiers"], ["6+"], msg=ctx)

                self.assertEqual(
                    (await client.get("/api/recipes/data", headers=headers)).status_code, 404, msg=ctx
                )
                self.assertEqual(
                    (await client.get("/apps/family-recipes", headers=headers)).status_code, 404, msg=ctx
                )
                self.assertEqual(
                    (await client.get("/api/admin/users", headers=headers)).status_code, 404, msg=ctx
                )

        # Expired guest token via cookie and X-Guest-Token header
        c_guest = self._new_client()
        self.assertEqual(
            (await c_guest.get("/api/recipes/data", headers={"X-Guest-Token": expired_guest})).status_code,
            404,
        )
        c_guest.cookies.set(config.GUEST_COOKIE_NAME, expired_guest)
        self.assertEqual((await c_guest.get("/api/recipes/data")).status_code, 404)

    async def test_logout_clears_browser_session_and_guest_cookies(self):
        """POST /api/auth/logout removes both user session and guest activation cookies."""
        # 1. Logged-in authorized user via Cookie
        cookie_client = await self._login_cookie_client("recipes_user", "recipes-pass-123")
        self.assertEqual((await cookie_client.get("/api/recipes/data")).status_code, 200)
        self.assertEqual((await cookie_client.get("/apps/family-recipes")).status_code, 200)

        r_logout = await cookie_client.post("/api/auth/logout")
        self.assertEqual(r_logout.status_code, 200)
        self.assertTrue(r_logout.json()["success"])

        r_me = await cookie_client.get("/api/auth/me")
        self.assertFalse(r_me.json()["is_authenticated"])
        self.assertEqual(r_me.json()["role"], "guest")
        self.assertNotIn("family-recipes", self._visible_slugs((await cookie_client.get("/api/services")).json()))
        self.assertEqual((await cookie_client.get("/apps/family-recipes")).status_code, 404)
        self.assertEqual((await cookie_client.get("/api/recipes/data")).status_code, 404)

        # 2. Activated guest via Cookie + native X-Guest-Token verification
        guest_client = self._new_client()
        r_act = await guest_client.post(
            "/api/auth/activate",
            headers={"X-Portal-Client": "native"},
            json={"code": "UNLOCK-RECIPES-9"},
        )
        self.assertEqual(r_act.status_code, 200)
        guest_header_token = r_act.json()["guest_token"]
        self.assertTrue(bool(guest_header_token))
        self.assertEqual((await guest_client.get("/api/recipes/data")).status_code, 200)

        # Fresh client with X-Guest-Token works
        native_guest = self._new_client()
        self.assertEqual(
            (await native_guest.get("/api/recipes/data", headers={"X-Guest-Token": guest_header_token})).status_code,
            200,
        )

        # After logout on browser guest client, cookie is cleared and access is lost
        await guest_client.post("/api/auth/logout")
        self.assertEqual((await guest_client.get("/api/recipes/data")).status_code, 404)
        self.assertEqual((await guest_client.get("/apps/family-recipes")).status_code, 404)

    async def test_permission_revocation_service_disable_and_user_demotion_take_effect_immediately(self):
        """Revoking DB grants, disabling a service, or demoting/deleting a user invalidates both Cookie and Bearer."""
        recipes_cookie = await self._login_cookie_client("recipes_user", "recipes-pass-123")
        recipes_bearer = await self._login_native_bearer("recipes_user", "recipes-pass-123")
        bearer_client = self._new_client()
        bearer_headers = {"Authorization": f"Bearer {recipes_bearer}"}
        admin_cookie = await self._login_cookie_client("admin_test", "admin-pass-123")

        # Sanity: both Cookie and Bearer initially have access
        self.assertEqual((await recipes_cookie.get("/api/recipes/data")).status_code, 200)
        self.assertEqual((await bearer_client.get("/api/recipes/data", headers=bearer_headers)).status_code, 200)

        # A. Admin disables service status -> card remains visible (is_available=False), launch/page/API return 404
        r_disable = await admin_cookie.patch(
            f"/api/admin/services/{self.service_ids['family-recipes']}/status",
            json={"status": "disabled"},
        )
        self.assertEqual(r_disable.status_code, 200)

        r_list_disabled = await bearer_client.get("/api/services", headers=bearer_headers)
        cards = {
            s["slug"]: s
            for g in r_list_disabled.json()["groups"]
            for s in g["services"]
        }
        self.assertIn("family-recipes", cards)
        self.assertFalse(cards["family-recipes"]["is_available"])
        self.assertEqual((await recipes_cookie.get("/apps/family-recipes")).status_code, 404)
        self.assertEqual((await bearer_client.get("/api/recipes/data", headers=bearer_headers)).status_code, 404)
        self.assertEqual(
            (await bearer_client.get("/api/native/descriptor/family-recipes", headers=bearer_headers)).status_code,
            404,
        )

        # Re-enable service so we can test grant revocation next
        r_enable = await admin_cookie.patch(
            f"/api/admin/services/{self.service_ids['family-recipes']}/status",
            json={"status": "active"},
        )
        self.assertEqual(r_enable.status_code, 200)
        self.assertEqual((await bearer_client.get("/api/recipes/data", headers=bearer_headers)).status_code, 200)

        # B. Revoke user's PermissionGrant in DB -> immediately hides card and blocks Cookie + Bearer
        with self.session_factory() as db:
            db.query(PermissionGrant).filter(
                PermissionGrant.user_id == self.user_ids["authorized"]
            ).delete()
            db.commit()

        self.assertNotIn("family-recipes", self._visible_slugs((await recipes_cookie.get("/api/services")).json()))
        self.assertNotIn(
            "family-recipes",
            self._visible_slugs((await bearer_client.get("/api/services", headers=bearer_headers)).json()),
        )
        self.assertEqual((await recipes_cookie.get("/apps/family-recipes")).status_code, 404)
        self.assertEqual((await recipes_cookie.get("/api/recipes/data")).status_code, 404)
        self.assertEqual((await bearer_client.get("/apps/family-recipes", headers=bearer_headers)).status_code, 404)
        self.assertEqual((await bearer_client.get("/api/recipes/data", headers=bearer_headers)).status_code, 404)

        # C. Demote a secondary admin -> existing Bearer immediately loses admin access (404)
        r_new_admin = await admin_cookie.post(
            "/api/admin/users",
            json={"username": "temp_admin", "password": "temp-admin-pass", "role": "admin", "user_tag": "管理员"},
        )
        self.assertEqual(r_new_admin.status_code, 200)
        temp_admin_id = r_new_admin.json()["id"]
        temp_admin_bearer = await self._login_native_bearer("temp_admin", "temp-admin-pass")
        temp_headers = {"Authorization": f"Bearer {temp_admin_bearer}"}
        self.assertEqual((await bearer_client.get("/api/admin/users", headers=temp_headers)).status_code, 200)

        r_demote = await admin_cookie.put(
            f"/api/admin/users/{temp_admin_id}",
            json={"role": "user"},
        )
        self.assertEqual(r_demote.status_code, 200)
        self.assertEqual((await bearer_client.get("/api/admin/users", headers=temp_headers)).status_code, 404)
        self.assertEqual((await bearer_client.get("/api/native/admin-schema", headers=temp_headers)).status_code, 404)

        # D. Delete user -> existing Bearer immediately reverts to anonymous
        r_delete = await admin_cookie.delete(f"/api/admin/users/{temp_admin_id}")
        self.assertEqual(r_delete.status_code, 200)
        r_deleted_me = await bearer_client.get("/api/auth/me", headers=temp_headers)
        self.assertFalse(r_deleted_me.json()["is_authenticated"])
        self.assertEqual(r_deleted_me.json()["role"], "guest")

    async def test_public_endpoints_and_independent_api_key_boundaries(self):
        """Verify public routes, public-read/auth-write notes, NOTIFY_API_KEY, and BOT_API_TOKEN boundaries."""
        anon = self._new_client()
        regular_cookie = await self._login_cookie_client("regular_user", "regular-pass-123")
        vault_cookie = await self._login_cookie_client("vault_user", "vault-pass-123")
        admin_cookie = await self._login_cookie_client("admin_test", "admin-pass-123")
        admin_bearer = await self._login_native_bearer("admin_test", "admin-pass-123")

        # 1. Public unauthenticated endpoints (never require login or API keys)
        r_health = await anon.get("/api/v1/notify/health")
        self.assertEqual(r_health.status_code, 200)
        self.assertEqual(r_health.json(), {"channels": ["bark"]})
        self.assertNotIn("fake-bark-device-key", r_health.text)

        r_tz = await anon.get("/api/widgets/timezones")
        self.assertEqual(r_tz.status_code, 200)
        self.assertIn("clocks", r_tz.json())

        r_reg_q = await anon.get("/api/auth/register-questions")
        self.assertEqual(r_reg_q.status_code, 200)
        self.assertIn("identity_questions", r_reg_q.json())

        # 2. Public 6+ notes: anonymous read-only (200 GET, 401 POST), user memo write (200), admin-only bulletin (403 for user)
        self.assertEqual((await anon.get("/api/notes")).status_code, 200)
        self.assertEqual(
            (await anon.post("/api/notes", json={"title": "anon", "content": "nope"})).status_code,
            401,
        )
        self.assertEqual(
            (await regular_cookie.post("/api/notes", json={"title": "memo", "content": "ok", "category": "memo"})).status_code,
            200,
        )
        self.assertEqual(
            (await regular_cookie.post("/api/notes", json={"title": "ann", "content": "no", "category": "bulletin"})).status_code,
            403,
        )
        self.assertEqual(
            (await admin_cookie.post("/api/notes", json={"title": "ann", "content": "yes", "category": "bulletin", "is_pinned": True})).status_code,
            200,
        )

        # 3. Notification Hub (NOTIFY_API_KEY):
        #    - POST /api/v1/notify ONLY accepts NOTIFY_API_KEY (401 even for Portal admin or BOT_API_TOKEN)
        #    - GET /api/v1/notify/logs accepts NOTIFY_API_KEY OR Portal admin (401 for non-admin or BOT_API_TOKEN)
        notify_msg = {"source": "perm-test", "title": "hello", "body": "world"}
        self.assertEqual((await anon.post("/api/v1/notify", json=notify_msg)).status_code, 401)
        self.assertEqual((await regular_cookie.post("/api/v1/notify", json=notify_msg)).status_code, 401)
        self.assertEqual((await admin_cookie.post("/api/v1/notify", json=notify_msg)).status_code, 401)
        self.assertEqual(
            (
                await anon.post(
                    "/api/v1/notify",
                    headers={"Authorization": f"Bearer {admin_bearer}"},
                    json=notify_msg,
                )
            ).status_code,
            401,
        )
        self.assertEqual(
            (
                await anon.post(
                    "/api/v1/notify",
                    headers={"Authorization": f"Bearer {TEST_BOT_TOKEN}"},
                    json=notify_msg,
                )
            ).status_code,
            401,
        )
        self.assertEqual(
            (
                await anon.post(
                    "/api/v1/notify",
                    headers={"X-Notify-Key": TEST_NOTIFY_KEY},
                    json=notify_msg,
                )
            ).status_code,
            200,
        )

        self.assertEqual((await anon.get("/api/v1/notify/logs")).status_code, 401)
        self.assertEqual((await regular_cookie.get("/api/v1/notify/logs")).status_code, 401)
        self.assertEqual(
            (await anon.get("/api/v1/notify/logs", headers={"Authorization": f"Bearer {TEST_BOT_TOKEN}"})).status_code,
            401,
        )
        self.assertEqual(
            (await anon.get("/api/v1/notify/logs", headers={"X-Notify-Key": TEST_NOTIFY_KEY})).status_code,
            200,
        )
        self.assertEqual((await admin_cookie.get("/api/v1/notify/logs")).status_code, 200)

        # 4. WxBot & Tasks (BOT_API_TOKEN or Portal admin; 401 for non-admin even if 15+ authorized, and 401 for NOTIFY_API_KEY)
        self.assertEqual((await anon.get("/api/tasks")).status_code, 401)
        self.assertEqual((await regular_cookie.get("/api/tasks")).status_code, 401)
        self.assertEqual((await vault_cookie.get("/api/tasks")).status_code, 401)
        self.assertEqual((await vault_cookie.get("/api/wxbot/status")).status_code, 401)
        self.assertEqual(
            (await anon.get("/api/tasks", headers={"Authorization": f"Bearer {TEST_NOTIFY_KEY}"})).status_code,
            401,
        )
        self.assertEqual(
            (await anon.get("/api/tasks", headers={"X-Bot-Token": TEST_BOT_TOKEN})).status_code,
            200,
        )
        self.assertEqual(
            (await anon.get("/api/wxbot/status", headers={"Authorization": f"Bearer {TEST_BOT_TOKEN}"})).status_code,
            200,
        )
        self.assertEqual((await admin_cookie.get("/api/tasks")).status_code, 200)
        self.assertEqual((await admin_cookie.get("/api/wxbot/status")).status_code, 200)

        # 5. Cross-boundary isolation: API keys CANNOT unlock Portal admin or Stealth 404 restricted apps
        for api_key_headers in (
            {"Authorization": f"Bearer {TEST_NOTIFY_KEY}", "X-Notify-Key": TEST_NOTIFY_KEY},
            {"Authorization": f"Bearer {TEST_BOT_TOKEN}", "X-Bot-Token": TEST_BOT_TOKEN},
        ):
            self.assertEqual((await anon.get("/api/admin/users", headers=api_key_headers)).status_code, 404)
            self.assertEqual((await anon.get("/api/recipes/data", headers=api_key_headers)).status_code, 404)
            self.assertEqual((await anon.get("/apps/family-recipes", headers=api_key_headers)).status_code, 404)


if __name__ == "__main__":
    unittest.main()
