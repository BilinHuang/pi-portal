"""Offline tests for activation/invite code boundaries and concurrent SQLite WAL redemption races."""
from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest

import httpx
from fastapi import FastAPI
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from backend.app import database
from backend.app.models import (
    ActivationCode,
    PermissionGrant,
    RegistrationInvite,
    Service,
    User,
    utc_now,
)
from backend.app.routers import auth, native, services
from backend.app.security import create_signed_token, hash_password


def _make_wal_engine(db_path: Path):
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 15},
        poolclass=NullPool,
    )
    event.listen(engine, "connect", database._set_sqlite_pragma)
    return engine


class RedemptionBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        auth._auth_limiter._buckets.clear()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db_path = Path(folder.name) / "redemption_boundary.db"
        self.engine = _make_wal_engine(self.db_path)
        self.addCleanup(self.engine.dispose)
        database.Base.metadata.create_all(self.engine)
        self.session_factory = sessionmaker(
            autocommit=False, autoflush=False, bind=self.engine
        )

        with self.session_factory() as db:
            self.alice = User(
                username="alice",
                password_hash=hash_password("pass-alice"),
                role="user",
                user_tag="普通",
            )
            self.bob = User(
                username="bob",
                password_hash=hash_password("pass-bob"),
                role="user",
                user_tag="普通",
            )
            self.charlie = User(
                username="charlie",
                password_hash=hash_password("pass-charlie"),
                role="user",
                user_tag="普通",
            )
            db.add_all(
                [
                    self.alice,
                    self.bob,
                    self.charlie,
                    Service(
                        slug="pi-status-note",
                        name="公告与便签",
                        description="public",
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
                        sort_order=3,
                    ),
                ]
            )
            db.commit()
            self.alice_id = self.alice.id
            self.bob_id = self.bob.id
            self.charlie_id = self.charlie.id

        def test_db():
            db = self.session_factory()
            try:
                yield db
            finally:
                db.close()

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
        auth._auth_limiter._buckets.clear()

    def _bearer_headers(self, user_id: int, username: str, ip: str) -> dict[str, str]:
        token = create_signed_token(
            {"user_id": user_id, "username": username, "role": "user"}
        )
        return {
            "Authorization": f"Bearer {token}",
            "X-Forwarded-For": ip,
        }

    async def test_valid_deactivated_and_missing_activation_codes(self):
        with self.session_factory() as db:
            db.add_all(
                [
                    ActivationCode(
                        code="VALID-12-TWO",
                        description="valid finite",
                        grant_tier="<=12+",
                        max_uses=2,
                        used_count=0,
                        is_active=True,
                    ),
                    ActivationCode(
                        code="DISABLED-18",
                        description="inactive code",
                        grant_tier="18+",
                        max_uses=5,
                        used_count=0,
                        is_active=False,
                    ),
                ]
            )
            db.commit()

        alice_headers = self._bearer_headers(self.alice_id, "alice", "10.0.1.1")

        # Missing code rejected with no side effects
        r_missing = await self.api.post(
            "/api/auth/activate",
            headers=alice_headers,
            json={"code": "NO-SUCH-CODE"},
        )
        self.assertEqual(r_missing.status_code, 400)

        # Deactivated code rejected (ActivationCode uses is_active rather than expires_at)
        r_disabled = await self.api.post(
            "/api/auth/activate",
            headers=alice_headers,
            json={"code": "DISABLED-18"},
        )
        self.assertEqual(r_disabled.status_code, 400)

        # Valid code (with surrounding whitespace) succeeds and persists grant + used_count
        r_ok = await self.api.post(
            "/api/auth/activate",
            headers=alice_headers,
            json={"code": "  VALID-12-TWO  "},
        )
        self.assertEqual(r_ok.status_code, 200)
        body = r_ok.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["unlocked_tiers"], ["6+", "9+", "12+"])
        self.assertEqual(body["remaining_uses"], 1)

        with self.session_factory() as db:
            ac_valid = db.query(ActivationCode).filter_by(code="VALID-12-TWO").one()
            ac_disabled = db.query(ActivationCode).filter_by(code="DISABLED-18").one()
            grants = db.query(PermissionGrant).filter_by(user_id=self.alice_id).all()
            self.assertEqual(ac_valid.used_count, 1)
            self.assertEqual(ac_disabled.used_count, 0)
            self.assertEqual(len(grants), 1)
            self.assertEqual(grants[0].source_code, "VALID-12-TWO")

    async def test_expired_and_reused_registration_invite_codes(self):
        now = utc_now()
        with self.session_factory() as db:
            db.add_all(
                [
                    RegistrationInvite(
                        code="REG-EXPIRED1",
                        user_tag="验证码",
                        grant_tier="<=12+",
                        is_used=False,
                        created_at=now - timedelta(hours=2),
                        expires_at=now - timedelta(minutes=1),
                    ),
                    RegistrationInvite(
                        code="REG-VALID001",
                        user_tag="验证码",
                        grant_tier="<=12+",
                        is_used=False,
                        created_at=now,
                        expires_at=now + timedelta(hours=1),
                    ),
                ]
            )
            db.commit()

        # Expired invite must be rejected with zero user/permission residue
        r_expired = await self.api.post(
            "/api/auth/register",
            headers={"X-Forwarded-For": "10.0.2.1"},
            json={
                "username": "late_user",
                "password": "password123",
                "invite_code": "REG-EXPIRED1",
            },
        )
        self.assertEqual(r_expired.status_code, 400)
        self.assertIn("有效期", r_expired.json()["detail"])

        with self.session_factory() as db:
            self.assertIsNone(db.query(User).filter_by(username="late_user").first())
            expired_inv = db.query(RegistrationInvite).filter_by(code="REG-EXPIRED1").one()
            self.assertFalse(expired_inv.is_used)
            self.assertIsNone(expired_inv.used_by)

        # Valid invite registers user once and marks invite used
        r_valid = await self.api.post(
            "/api/auth/register",
            headers={"X-Forwarded-For": "10.0.2.2"},
            json={
                "username": "fresh_user",
                "password": "password123",
                "invite_code": "reg-valid001",
            },
        )
        self.assertEqual(r_valid.status_code, 200)
        self.assertEqual(r_valid.json()["unlocked_tiers"], ["6+", "9+", "12+"])

        # Second attempt with the already-used invite must fail with no residue
        r_reused = await self.api.post(
            "/api/auth/register",
            headers={"X-Forwarded-For": "10.0.2.3"},
            json={
                "username": "second_user",
                "password": "password123",
                "invite_code": "REG-VALID001",
            },
        )
        self.assertEqual(r_reused.status_code, 400)

        with self.session_factory() as db:
            fresh_user = db.query(User).filter_by(username="fresh_user").first()
            self.assertIsNotNone(fresh_user)
            self.assertIsNone(db.query(User).filter_by(username="second_user").first())
            inv = db.query(RegistrationInvite).filter_by(code="REG-VALID001").one()
            self.assertTrue(inv.is_used)
            self.assertEqual(inv.used_by, "fresh_user")

    async def test_exhausted_and_duplicate_redemption_rules(self):
        with self.session_factory() as db:
            db.add_all(
                [
                    ActivationCode(
                        code="ONCE-ONLY",
                        description="single use",
                        grant_tier="18+",
                        max_uses=1,
                        used_count=0,
                        is_active=True,
                    ),
                    ActivationCode(
                        code="ZERO-CAP",
                        description="already exhausted",
                        grant_tier="18+",
                        max_uses=0,
                        used_count=0,
                        is_active=True,
                    ),
                ]
            )
            db.commit()

        alice_headers = self._bearer_headers(self.alice_id, "alice", "10.0.3.1")
        bob_headers = self._bearer_headers(self.bob_id, "bob", "10.0.3.2")

        # Zero-capacity code is immediately exhausted
        r_zero = await self.api.post(
            "/api/auth/activate",
            headers=alice_headers,
            json={"code": "ZERO-CAP"},
        )
        self.assertEqual(r_zero.status_code, 400)

        # Alice consumes the single slot
        r_first = await self.api.post(
            "/api/auth/activate",
            headers=alice_headers,
            json={"code": "ONCE-ONLY"},
        )
        self.assertEqual(r_first.status_code, 200)
        self.assertEqual(r_first.json()["remaining_uses"], 0)

        # Alice redeeming the same code again is idempotent (200, no extra count or grant)
        r_dup = await self.api.post(
            "/api/auth/activate",
            headers=alice_headers,
            json={"code": "ONCE-ONLY"},
        )
        self.assertEqual(r_dup.status_code, 200)
        self.assertEqual(r_dup.json()["remaining_uses"], 0)
        self.assertIn("已具备", r_dup.json()["message"])

        # Bob is rejected because the code is exhausted
        r_bob = await self.api.post(
            "/api/auth/activate",
            headers=bob_headers,
            json={"code": "ONCE-ONLY"},
        )
        self.assertEqual(r_bob.status_code, 400)
        self.assertIn("上限", r_bob.json()["detail"])

        with self.session_factory() as db:
            ac = db.query(ActivationCode).filter_by(code="ONCE-ONLY").one()
            self.assertEqual(ac.used_count, 1)
            grants = db.query(PermissionGrant).filter_by(source_code="ONCE-ONLY").all()
            self.assertEqual(len(grants), 1)
            self.assertEqual(grants[0].user_id, self.alice_id)

        # Guest duplicate redemption with X-Guest-Token is also idempotent
        with self.session_factory() as db:
            db.add(
                ActivationCode(
                    code="GUEST-ONCE",
                    description="guest single use",
                    grant_tier="9+",
                    max_uses=1,
                    used_count=0,
                    is_active=True,
                )
            )
            db.commit()

        r_g1 = await self.api.post(
            "/api/auth/activate",
            headers={"X-Portal-Client": "native", "X-Forwarded-For": "10.0.3.3"},
            json={"code": "GUEST-ONCE"},
        )
        self.assertEqual(r_g1.status_code, 200)
        guest_token = r_g1.json()["guest_token"]
        self.assertTrue(bool(guest_token))

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://portal.test",
        ) as guest_client:
            r_g2 = await guest_client.post(
                "/api/auth/activate",
                headers={
                    "X-Portal-Client": "native",
                    "X-Guest-Token": guest_token,
                    "X-Forwarded-For": "10.0.3.4",
                },
                json={"code": "GUEST-ONCE"},
            )
            self.assertEqual(r_g2.status_code, 200)
            self.assertIn("已具备", r_g2.json()["message"])

        with self.session_factory() as db:
            ac_guest = db.query(ActivationCode).filter_by(code="GUEST-ONCE").one()
            self.assertEqual(ac_guest.used_count, 1)
            self.assertEqual(
                db.query(PermissionGrant).filter_by(source_code="GUEST-ONCE").count(),
                1,
            )

    async def test_unlimited_uses_and_specific_service_grant(self):
        with self.session_factory() as db:
            db.add_all(
                [
                    ActivationCode(
                        code="INFINITE-15",
                        description="unlimited tier",
                        grant_tier="15+",
                        max_uses=-1,
                        used_count=0,
                        is_active=True,
                    ),
                    ActivationCode(
                        code="APP-NOVEL-ONLY",
                        description="single service grant",
                        grant_tier=None,
                        grant_service_slug="novel-reader",
                        max_uses=2,
                        used_count=0,
                        is_active=True,
                    ),
                ]
            )
            db.commit()

        users = [
            (self.alice_id, "alice", "10.0.4.1"),
            (self.bob_id, "bob", "10.0.4.2"),
            (self.charlie_id, "charlie", "10.0.4.3"),
        ]
        for uid, uname, ip in users:
            resp = await self.api.post(
                "/api/auth/activate",
                headers=self._bearer_headers(uid, uname, ip),
                json={"code": "INFINITE-15"},
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json()["remaining_uses"], -1)
            self.assertIn("15+", resp.json()["unlocked_tiers"])

        with self.session_factory() as db:
            ac_inf = db.query(ActivationCode).filter_by(code="INFINITE-15").one()
            self.assertEqual(ac_inf.used_count, 3)
            self.assertEqual(
                db.query(PermissionGrant).filter_by(source_code="INFINITE-15").count(),
                3,
            )

        # Specific service grant unlocks ONLY novel-reader, not other 18+ apps (story-studio)
        alice_headers = self._bearer_headers(self.alice_id, "alice", "10.0.4.4")
        r_before = await self.api.get(
            "/api/native/descriptor/novel-reader", headers=alice_headers
        )
        self.assertEqual(r_before.status_code, 404)

        r_app = await self.api.post(
            "/api/auth/activate",
            headers=alice_headers,
            json={"code": "APP-NOVEL-ONLY"},
        )
        self.assertEqual(r_app.status_code, 200)
        self.assertEqual(r_app.json()["unlocked_services"], ["novel-reader"])
        self.assertNotIn("18+", r_app.json()["unlocked_tiers"])

        r_allowed = await self.api.get(
            "/api/native/descriptor/novel-reader", headers=alice_headers
        )
        self.assertEqual(r_allowed.status_code, 200)
        self.assertEqual(r_allowed.json()["slug"], "novel-reader")

        r_denied = await self.api.get(
            "/api/native/descriptor/story-studio", headers=alice_headers
        )
        self.assertEqual(r_denied.status_code, 404)


class RedemptionRaceTests(unittest.TestCase):
    RACE_ROUNDS = 100
    SAME_USER_RACE_ROUNDS = 30
    BARRIER_TIMEOUT_SEC = 5.0
    THREAD_JOIN_TIMEOUT_SEC = 10.0

    def setUp(self):
        auth._auth_limiter._buckets.clear()
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.db_path = Path(self.folder.name) / "redemption_races.db"
        self.engine = _make_wal_engine(self.db_path)
        self.addCleanup(self.engine.dispose)
        database.Base.metadata.create_all(self.engine)
        self.session_factory = sessionmaker(
            autocommit=False, autoflush=False, bind=self.engine
        )

        # Verify on-disk SQLite WAL mode is active
        with self.engine.connect() as conn:
            mode = conn.execute(text("PRAGMA journal_mode;")).scalar()
            self.assertEqual(str(mode).lower(), "wal")

        with self.session_factory() as db:
            u0 = User(
                username="seed_holder",
                password_hash=hash_password("pass-0"),
                role="user",
                user_tag="普通",
            )
            u1 = User(
                username="racer_a",
                password_hash=hash_password("pass-a"),
                role="user",
                user_tag="普通",
            )
            u2 = User(
                username="racer_b",
                password_hash=hash_password("pass-b"),
                role="user",
                user_tag="普通",
            )
            db.add_all([u0, u1, u2])
            db.commit()
            self.seed_holder_id = u0.id
            self.racer_a_id = u1.id
            self.racer_b_id = u2.id

    def tearDown(self):
        auth._auth_limiter._buckets.clear()

    def _run_concurrent_activate_pair(
        self,
        code_str: str,
        user_a: tuple[int, str, str],
        user_b: tuple[int, str, str],
    ) -> dict:
        # Two completely independent SQLite WAL engines/connections (NullPool)
        engine_a = _make_wal_engine(self.db_path)
        engine_b = _make_wal_engine(self.db_path)
        session_a = sessionmaker(autocommit=False, autoflush=False, bind=engine_a)
        session_b = sessionmaker(autocommit=False, autoflush=False, bind=engine_b)

        barrier = threading.Barrier(2, timeout=self.BARRIER_TIMEOUT_SEC)
        conn_ids: list[int] = []
        conn_ids_lock = threading.Lock()
        results: dict[str, dict] = {}

        def build_app(session_maker):
            app = FastAPI()
            app.include_router(auth.router)

            def override_db():
                db = session_maker()
                try:
                    raw = db.connection().connection.dbapi_connection
                    with conn_ids_lock:
                        conn_ids.append(id(raw))
                    yield db
                finally:
                    db.close()

            app.dependency_overrides[database.get_db] = override_db
            return app

        app_a = build_app(session_a)
        app_b = build_app(session_b)

        def worker(label: str, app: FastAPI, user_id: int, username: str, ip: str):
            token = create_signed_token(
                {"user_id": user_id, "username": username, "role": "user"}
            )
            headers = {
                "Authorization": f"Bearer {token}",
                "X-Forwarded-For": ip,
            }

            async def call_activate():
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app, raise_app_exceptions=True),
                    base_url="http://portal.test",
                ) as client:
                    barrier.wait(timeout=self.BARRIER_TIMEOUT_SEC)
                    return await client.post(
                        "/api/auth/activate",
                        headers=headers,
                        json={"code": code_str},
                    )

            try:
                resp = asyncio.run(call_activate())
                results[label] = {
                    "user_id": user_id,
                    "status_code": resp.status_code,
                    "body": (
                        resp.json()
                        if resp.headers.get("content-type", "").startswith(
                            "application/json"
                        )
                        else resp.text
                    ),
                    "error": None,
                }
            except Exception as exc:  # noqa: BLE001 - capture unhandled server/DB errors
                results[label] = {
                    "user_id": user_id,
                    "status_code": None,
                    "body": None,
                    "error": f"{type(exc).__name__}: {exc}",
                }

        try:
            t_a = threading.Thread(target=worker, args=("a", app_a, *user_a))
            t_b = threading.Thread(target=worker, args=("b", app_b, *user_b))
            t_a.start()
            t_b.start()
            t_a.join(timeout=self.THREAD_JOIN_TIMEOUT_SEC)
            t_b.join(timeout=self.THREAD_JOIN_TIMEOUT_SEC)
            self.assertFalse(t_a.is_alive(), f"{code_str}: thread A timed out")
            self.assertFalse(t_b.is_alive(), f"{code_str}: thread B timed out")
        finally:
            engine_a.dispose()
            engine_b.dispose()

        # Verify two distinct DB connections participated
        self.assertEqual(
            len(set(conn_ids)),
            2,
            f"{code_str}: expected 2 independent DB connections",
        )

        # Inspect persisted SQLite state directly
        with sqlite3.connect(self.db_path) as raw_conn:
            used_count, max_uses = raw_conn.execute(
                "SELECT used_count, max_uses FROM activation_codes WHERE code = ?",
                (code_str,),
            ).fetchone()
            grant_user_ids = [
                row[0]
                for row in raw_conn.execute(
                    "SELECT user_id FROM user_permissions WHERE source_code = ? ORDER BY id",
                    (code_str,),
                ).fetchall()
            ]

        return {
            "code": code_str,
            "results": results,
            "used_count": used_count,
            "max_uses": max_uses,
            "grant_user_ids": grant_user_ids,
        }

    def test_concurrent_last_slot_redemption_100_rounds(self):
        failures: list[str] = []
        passed_rounds = 0

        for round_idx in range(self.RACE_ROUNDS):
            auth._auth_limiter._buckets.clear()
            code_str = f"LAST-SLOT-{round_idx:03d}"
            with self.session_factory() as db:
                db.add(
                    ActivationCode(
                        code=code_str,
                        description=f"round {round_idx} last slot",
                        grant_tier="18+",
                        max_uses=2,
                        used_count=1,
                        is_active=True,
                    )
                )
                db.add(
                    PermissionGrant(
                        user_id=self.seed_holder_id,
                        unlocked_tier="18+",
                        source_code=code_str,
                    )
                )
                db.commit()

            outcome = self._run_concurrent_activate_pair(
                code_str=code_str,
                user_a=(self.racer_a_id, "racer_a", f"10.1.{round_idx}.1"),
                user_b=(self.racer_b_id, "racer_b", f"10.1.{round_idx}.2"),
            )
            res_a = outcome["results"]["a"]
            res_b = outcome["results"]["b"]
            statuses = sorted(
                [
                    r["status_code"] if r["status_code"] is not None else -1
                    for r in (res_a, res_b)
                ]
            )
            errors = [r["error"] for r in (res_a, res_b) if r["error"]]
            new_grant_user_ids = [
                uid for uid in outcome["grant_user_ids"] if uid != self.seed_holder_id
            ]

            round_issues: list[str] = []
            if errors:
                round_issues.append(f"unhandled_errors={errors}")
            if statuses != [200, 400]:
                round_issues.append(f"statuses={statuses} (expected [200, 400])")
            if outcome["used_count"] != outcome["max_uses"]:
                round_issues.append(
                    f"used_count={outcome['used_count']} != max_uses={outcome['max_uses']}"
                )
            if len(new_grant_user_ids) != 1:
                round_issues.append(
                    f"new_grants={new_grant_user_ids} (expected exactly 1)"
                )
            else:
                winner_uid = new_grant_user_ids[0]
                winner_entries = [r for r in (res_a, res_b) if r["user_id"] == winner_uid]
                loser_entries = [r for r in (res_a, res_b) if r["user_id"] != winner_uid]
                if not winner_entries or winner_entries[0]["status_code"] != 200:
                    round_issues.append("grant holder did not receive HTTP 200")
                if not loser_entries or loser_entries[0]["status_code"] != 400:
                    round_issues.append("non-grant holder did not receive HTTP 400")

            if round_issues:
                failures.append(f"round {round_idx:03d}: " + "; ".join(round_issues))
            else:
                passed_rounds += 1

        self.assertEqual(
            failures,
            [],
            msg=(
                f"Concurrent last-slot race failed in {len(failures)}/{self.RACE_ROUNDS} rounds "
                f"(passed {passed_rounds}/{self.RACE_ROUNDS}):\n"
                + "\n".join(failures[:20])
            ),
        )

    def test_same_user_concurrent_duplicate_redemption(self):
        failures: list[str] = []
        passed_rounds = 0

        for round_idx in range(self.SAME_USER_RACE_ROUNDS):
            auth._auth_limiter._buckets.clear()
            code_str = f"DUP-RACE-{round_idx:03d}"
            with self.session_factory() as db:
                db.add(
                    ActivationCode(
                        code=code_str,
                        description=f"round {round_idx} same user duplicate",
                        grant_tier="15+",
                        max_uses=5,
                        used_count=0,
                        is_active=True,
                    )
                )
                db.commit()

            outcome = self._run_concurrent_activate_pair(
                code_str=code_str,
                user_a=(self.racer_a_id, "racer_a", f"10.2.{round_idx}.1"),
                user_b=(self.racer_a_id, "racer_a", f"10.2.{round_idx}.2"),
            )
            res_a = outcome["results"]["a"]
            res_b = outcome["results"]["b"]
            statuses = sorted(
                [
                    r["status_code"] if r["status_code"] is not None else -1
                    for r in (res_a, res_b)
                ]
            )
            errors = [r["error"] for r in (res_a, res_b) if r["error"]]

            round_issues: list[str] = []
            if errors:
                round_issues.append(f"unhandled_errors={errors}")
            if statuses != [200, 200]:
                round_issues.append(f"statuses={statuses} (expected [200, 200])")
            if outcome["used_count"] != 1:
                round_issues.append(f"used_count={outcome['used_count']} (expected 1)")
            if outcome["grant_user_ids"] != [self.racer_a_id]:
                round_issues.append(
                    f"grants={outcome['grant_user_ids']} (expected [{self.racer_a_id}])"
                )

            if round_issues:
                failures.append(f"round {round_idx:03d}: " + "; ".join(round_issues))
            else:
                passed_rounds += 1

        self.assertEqual(
            failures,
            [],
            msg=(
                f"Same-user concurrent duplicate redemption failed in "
                f"{len(failures)}/{self.SAME_USER_RACE_ROUNDS} rounds "
                f"(passed {passed_rounds}/{self.SAME_USER_RACE_ROUNDS}):\n"
                + "\n".join(failures[:20])
            ),
        )


if __name__ == "__main__":
    unittest.main()
