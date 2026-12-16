"""Offline regression tests for the UNSW myPlan watcher.

Covers first read, deduplication on unchanged values, score changes,
auth expiry and recovery, missing/invalid fields, timeouts and retries,
state persistence/recovery, cross-process file locking, and backoff/cadence.
All tests use synthetic responses, temporary directories, and loopback stubs.
"""
import asyncio
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import urlunsplit
from urllib.request import HTTPHandler, ProxyHandler, build_opener
from urllib.response import addinfourl

WATCHER_DIR = Path(__file__).resolve().parents[1]
if str(WATCHER_DIR) not in sys.path:
    sys.path.insert(0, str(WATCHER_DIR))

from playwright.async_api import Error as BrowserError
from playwright.async_api import TimeoutError as BrowserTimeout

import cadence
import capture
import config as watcher_config
import watcher
from config import Config
from extractor import FieldError, Reading, extract
from notify import NotifyClient
from state import Busy, SYDNEY, State, locked

BASE_TIME = datetime(2026, 12, 5, 9, 0, tzinfo=SYDNEY)  # Inside 2026 T3 window
TEST_CONFIG = Config(
    url="http://localhost/audit",
    headless=True,
    executable=None,
    notify_url="http://127.0.0.1:8000/api/v1/notify",
    api_key="test-only-key",
    change_bark_level="critical",
)


def make_url(host, path="/", scheme="https", query=""):
    return urlunsplit((scheme, host, path, query, ""))


def make_reply(
    body,
    status=200,
    url="https://example.test/api/GetAuditInfo?x=1",
    kind="fetch",
    raw_text=None,
):
    text_val = raw_text if raw_text is not None else json.dumps(body)
    return SimpleNamespace(
        status=status,
        url=url,
        request=SimpleNamespace(resource_type=kind),
        text=AsyncMock(return_value=text_val),
    )


class FakePage:
    """Minimal Playwright Page double for offline capture.observe tests."""

    def __init__(
        self,
        responses=None,
        final_url="https://example.test/audit",
        goto_status=200,
        goto_exc=None,
        emit_event=None,
    ):
        self.responses = list(responses or [])
        self.url = final_url
        self.goto_status = goto_status
        self.goto_exc = goto_exc
        self.emit_event = emit_event
        self.listeners = {}

    def on(self, name, callback):
        self.listeners[name] = callback

    def remove_listener(self, name, callback):
        if self.listeners.get(name) is callback:
            del self.listeners[name]

    async def goto(self, *args, **kwargs):
        if self.goto_exc is not None:
            raise self.goto_exc
        for response in self.responses:
            self.listeners["response"](response)
        if self.emit_event:
            self.listeners[self.emit_event]()
        return SimpleNamespace(status=self.goto_status)


class IsolatedWatcherTestCase(unittest.IsolatedAsyncioTestCase):
    """Base test case isolating temp state, cadence DB, and notify client."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.state_path = self.directory / "state.json"
        self.db_path = self.directory / "windows.db"
        self.client = Mock()

        db_patch = patch.object(cadence, "DB", self.db_path)
        state_patch = patch.object(cadence, "STATE_FILE", self.state_path)
        db_patch.start()
        state_patch.start()
        self.addCleanup(db_patch.stop)
        self.addCleanup(state_patch.stop)

    def sent_events(self):
        return [call.args[0] for call in self.client.send.call_args_list]

    async def run_check(self, page, stamp=BASE_TIME, cfg=TEST_CONFIG, manual=False):
        async def fake_capture(config, directory, is_manual, on_invalid):
            return await capture.observe(page, config.url, is_manual, on_invalid)

        with patch.object(watcher, "capture", fake_capture), patch.object(
            watcher, "now", return_value=stamp
        ):
            return await watcher.check(cfg, self.directory, self.client, manual=manual)


class FirstReadAndDeduplicationTests(IsolatedWatcherTestCase):
    async def test_first_read_persists_baseline_history_and_only_sends_heartbeat(self):
        page = FakePage([make_reply({"audit": {"summary": [{"c_gpa": "82.75"}]}})])
        code = await self.run_check(page, BASE_TIME)

        self.assertEqual(code, 0)
        state = State.read(self.state_path)
        self.assertEqual(state.last_c_gpa, "82.75")
        self.assertEqual(state.last_json_path, "$.audit.summary[0].c_gpa")
        self.assertEqual(state.last_checked_at, BASE_TIME.isoformat(timespec="seconds"))
        self.assertEqual(state.last_success_at, BASE_TIME.isoformat(timespec="seconds"))
        self.assertEqual(state.auth_status, "ok")
        self.assertEqual(state.consecutive_failures, 0)
        self.assertEqual(state.pending, [])
        self.assertEqual(
            state.history,
            [{"at": BASE_TIME.isoformat(timespec="seconds"), "value": "82.75", "term": "2026 T3"}],
        )

        events = self.sent_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["level"], "info")
        self.assertEqual(events[0]["bark_id"], "myplan-heartbeat")
        self.assertEqual(events[0]["title"], "❤️09:00(cwam: 82.75)")
        self.assertNotIn("CWAM 更新", events[0]["title"])

    async def test_identical_numeric_and_text_results_do_not_duplicate_change_alerts(self):
        # Equivalent numeric forms: float, trailing zeros, padded string
        for offset_min, val in enumerate([83.5, "83.50", " 83.500 "]):
            stamp = BASE_TIME + timedelta(minutes=60 * offset_min)
            code = await self.run_check(FakePage([make_reply({"c_gpa": val})]), stamp)
            self.assertEqual(code, 0)

        events = self.sent_events()
        self.assertEqual(len(events), 3)
        self.assertTrue(all(e.get("bark_id") == "myplan-heartbeat" for e in events))
        self.assertFalse(any(e["level"] == "critical" for e in events))
        self.assertEqual(len(State.read(self.state_path).history), 3)

        # Equivalent non-numeric strings with surrounding whitespace
        self.client.send.reset_mock()
        state = State(last_c_gpa="HD", last_success_at=BASE_TIME.isoformat(timespec="seconds"))
        state.save(self.state_path)
        code = await self.run_check(
            FakePage([make_reply({"c_gpa": "  HD  "})]), BASE_TIME + timedelta(hours=4)
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(self.sent_events()), 1)
        self.assertEqual(self.sent_events()[0]["bark_id"], "myplan-heartbeat")


class ScoreChangeTests(IsolatedWatcherTestCase):
    async def test_score_increase_decrease_and_non_numeric_transition(self):
        await self.run_check(FakePage([make_reply({"c_gpa": 80.0})]), BASE_TIME)
        # Increase
        t1 = BASE_TIME + timedelta(hours=1)
        await self.run_check(FakePage([make_reply({"c_gpa": "80.25"})]), t1)
        # Decrease with timeSensitive bark level
        t2 = BASE_TIME + timedelta(hours=2)
        await self.run_check(
            FakePage([make_reply({"c_gpa": 79.75})]),
            t2,
            cfg=replace(TEST_CONFIG, change_bark_level="timeSensitive"),
        )
        # Numeric -> non-numeric (diff not computable)
        t3 = BASE_TIME + timedelta(hours=3)
        await self.run_check(FakePage([make_reply({"c_gpa": "Pending"})]), t3)
        # Non-numeric -> numeric (diff not computable)
        t4 = BASE_TIME + timedelta(hours=4)
        await self.run_check(FakePage([make_reply({"c_gpa": 81.5})]), t4)

        changes = [e for e in self.sent_events() if e["level"] == "critical"]
        self.assertEqual(len(changes), 4)

        inc, dec, to_text, from_text = changes
        self.assertEqual(inc["title"], "🚨 CWAM 更新: 80.0 → 80.25")
        self.assertIn("差值: +0.25", inc["body"])
        self.assertEqual(inc["bark_level"], "critical")
        self.assertEqual(inc["dedup_key"], "myplan-cwam-80.25")

        self.assertEqual(dec["title"], "🚨 CWAM 更新: 80.25 → 79.75")
        self.assertIn("差值: -0.50", dec["body"])
        self.assertEqual(dec["bark_level"], "timeSensitive")

        self.assertEqual(to_text["title"], "🚨 CWAM 更新: 79.75 → Pending")
        self.assertNotIn("差值:", to_text["body"])

        self.assertEqual(from_text["title"], "🚨 CWAM 更新: Pending → 81.5")
        self.assertNotIn("差值:", from_text["body"])

    async def test_score_change_persisted_before_delivery_and_not_duplicated_on_retry(self):
        await self.run_check(FakePage([make_reply({"c_gpa": 82.0})]), BASE_TIME)
        self.client.send.reset_mock()

        # Simulate push hub outage during score change
        self.client.send.side_effect = OSError("connection refused")
        t1 = BASE_TIME + timedelta(hours=1)
        code = await self.run_check(FakePage([make_reply({"c_gpa": 83.25})]), t1)
        self.assertEqual(code, 1)

        persisted = State.read(self.state_path)
        self.assertEqual(persisted.last_c_gpa, 83.25)
        self.assertEqual(len(persisted.pending), 2)

        # Next check sees the same new score while push hub recovers:
        # must replay the single change alert and coalesce heartbeats into the latest one.
        self.client.send.reset_mock(side_effect=True)
        t2 = BASE_TIME + timedelta(hours=2)
        code = await self.run_check(FakePage([make_reply({"c_gpa": "83.25"})]), t2)
        self.assertEqual(code, 0)

        replayed = self.sent_events()
        self.assertEqual([e["level"] for e in replayed], ["critical", "info"])
        self.assertEqual(replayed[0]["title"], "🚨 CWAM 更新: 82.0 → 83.25")
        self.assertEqual(replayed[1]["title"], "❤️11:00(cwam: 83.25)")
        self.assertEqual(State.read(self.state_path).pending, [])


class AuthExpiryAndRecoveryTests(IsolatedWatcherTestCase):
    async def test_auth_expired_all_detection_paths_and_sso_host_filtering(self):
        # 1. Document HTTP 401/403
        for status in (401, 403):
            page = FakePage([], goto_status=status)
            with self.assertRaisesRegex(capture.AuthExpired, f"审计页面 HTTP {status}"):
                await capture.observe(page, TEST_CONFIG.url, False, None)
            self.assertFalse(page.listeners)

        # 2. API HTTP 401/403
        for status in (401, 403):
            page = FakePage([make_reply({}, status=status)])
            with self.assertRaisesRegex(capture.AuthExpired, f"getauditinfo HTTP {status}"):
                await capture.observe(page, TEST_CONFIG.url, False, None)
            self.assertFalse(page.listeners)

        # 3. 200 JSON response but page navigated to SSO host
        page = FakePage(
            [make_reply({"c_gpa": 85})],
            final_url=make_url("sso.unsw.edu.au", "/login"),
        )
        with self.assertRaisesRegex(capture.AuthExpired, "sso.unsw.edu.au"):
            await capture.observe(page, TEST_CONFIG.url, False, None)

        # 4. BrowserError while landed on SSO host
        page = FakePage(
            [],
            final_url="https://login.microsoftonline.com/signin",
            goto_exc=BrowserError("net::ERR_ABORTED"),
        )
        with self.assertRaisesRegex(capture.AuthExpired, "login.microsoftonline.com"):
            await capture.observe(page, TEST_CONFIG.url, False, None)

        # 5. SSO host matching vs non-SSO lookalikes
        for host, expected in [
            ("login.microsoftonline.com", "login.microsoftonline.com"),
            ("sso.unsw.edu.au", "sso.unsw.edu.au"),
            ("adfs.unsw.edu.au", "adfs.unsw.edu.au"),
            ("adfs", "adfs"),
            ("sso.unsw.edu.au.example.org", None),
            ("example.test", None),
        ]:
            self.assertEqual(capture.sso_host(make_url(host, "/login")), expected)

    async def test_auth_expired_resets_failure_count_preserves_baseline_dedups_pending_and_recovers(
        self,
    ):
        await self.run_check(FakePage([make_reply({"c_gpa": 81.0})]), BASE_TIME)
        # Accumulate 2 non-auth failures
        for step in (1, 2):
            await self.run_check(
                FakePage([make_reply({})]), BASE_TIME + timedelta(minutes=10 * step)
            )
        self.assertEqual(State.read(self.state_path).consecutive_failures, 2)
        self.client.send.reset_mock()

        # Auth expiry while push hub is down: pending must deduplicate repeated expiries
        self.client.send.side_effect = OSError("hub down")
        t_exp1 = BASE_TIME + timedelta(hours=1)
        await self.run_check(FakePage([make_reply({}, status=401)]), t_exp1)
        t_exp2 = BASE_TIME + timedelta(hours=2)
        await self.run_check(FakePage([make_reply({}, status=403)]), t_exp2)

        mid = State.read(self.state_path)
        self.assertEqual(mid.auth_status, "expired")
        self.assertEqual(mid.consecutive_failures, 0)
        self.assertEqual(mid.last_c_gpa, 81.0)
        auth_pending = [
            item for item in mid.pending if item["event"].get("dedup_key") == "myplan-auth-expired"
        ]
        self.assertEqual(len(auth_pending), 1)

        # Hub recovers on next expiry -> delivers once and sets 6h cooldown
        self.client.send.reset_mock(side_effect=True)
        t_exp3 = BASE_TIME + timedelta(hours=3)
        await self.run_check(FakePage([make_reply({}, status=401)]), t_exp3)
        self.assertEqual(len(self.sent_events()), 1)
        self.assertEqual(self.sent_events()[0]["dedup_key"], "myplan-auth-expired")

        # Within 6h cooldown -> no duplicate alert
        await self.run_check(
            FakePage([make_reply({}, status=401)]), t_exp3 + timedelta(hours=5, minutes=59)
        )
        self.assertEqual(len(self.sent_events()), 1)

        # At 6h boundary -> allowed again
        t_exp4 = t_exp3 + timedelta(hours=6)
        await self.run_check(FakePage([make_reply({}, status=401)]), t_exp4)
        self.assertEqual(len(self.sent_events()), 2)

        # Recovery with simultaneous score change emits change + recovery + heartbeat
        self.client.send.reset_mock()
        t_rec = t_exp4 + timedelta(minutes=30)
        code = await self.run_check(FakePage([make_reply({"c_gpa": 82.0})]), t_rec)
        self.assertEqual(code, 0)
        events = self.sent_events()
        self.assertEqual([e["level"] for e in events], ["critical", "info", "info"])
        self.assertIn("CWAM 更新: 81.0 → 82.0", events[0]["title"])
        self.assertEqual(events[1]["title"], "myPlan 登录已恢复")
        self.assertEqual(events[2]["bark_id"], "myplan-heartbeat")
        final = State.read(self.state_path)
        self.assertEqual(
            (final.auth_status, final.consecutive_failures, final.last_c_gpa),
            ("ok", 0, 82.0),
        )


class MissingAndInvalidFieldTests(IsolatedWatcherTestCase):
    def test_missing_blank_nonfinite_and_container_fields(self):
        cases = [
            ({}, "匹配数=0"),
            ({"nested": [{"c_gpa_alt": 80}]}, "匹配数=0"),
            ({"a": {"c_gpa": 80}, "b": [{"c_gpa": 81}]}, r"\$\.a\.c_gpa.*\$\.b\[0\]\.c_gpa"),
            ({"c_gpa": ""}, "str"),
            ({"c_gpa": "   \t\n  "}, "str"),
            ({"c_gpa": float("nan")}, "超出可存储范围"),
            ({"c_gpa": float("inf")}, "超出可存储范围"),
            ({"c_gpa": float("-inf")}, "超出可存储范围"),
            ({"c_gpa": []}, "list"),
            ({"c_gpa": {"value": 80}}, "dict"),
        ]
        for payload, pattern in cases:
            with self.subTest(payload=payload), self.assertRaisesRegex(FieldError, pattern):
                extract(payload)

    async def test_field_error_replaces_label_preserves_baseline_and_increments_failures(self):
        await self.run_check(FakePage([make_reply({"c_gpa": "84.0"})]), BASE_TIME)
        self.client.send.reset_mock()

        code = await self.run_check(
            FakePage([make_reply({"audit": {"other": 1}})]), BASE_TIME + timedelta(hours=1)
        )
        self.assertEqual(code, 1)
        state = State.read(self.state_path)
        self.assertEqual(state.last_c_gpa, "84.0")
        self.assertEqual(state.consecutive_failures, 1)

        events = self.sent_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["level"], "warning")
        self.assertEqual(events[0]["title"], "myPlan cwam 字段异常")
        self.assertIn("中 cwam 匹配数=0", events[0]["body"])
        self.assertNotIn("中 c_gpa 匹配数", events[0]["body"])


class TimeoutAndTransportTests(IsolatedWatcherTestCase):
    async def test_capture_timeout_and_browser_network_errors(self):
        # Timeout carries last_issue from prior HTTP 500
        with patch.object(capture, "TIMEOUT", 0.01):
            page = FakePage([make_reply({}, status=500)])
            with self.assertRaisesRegex(capture.CaptureTimeout, "getauditinfo HTTP 500"):
                await capture.observe(page, TEST_CONFIG.url, False, None)
            self.assertFalse(page.listeners)

        # BrowserError timeout codes map to CaptureTimeout
        private_url = make_url("example.test", "/private")
        for err_code in ("net::ERR_TIMED_OUT", "net::ERR_CONNECTION_TIMED_OUT"):
            page = FakePage(goto_exc=BrowserError(f"Page.goto: {err_code} at {private_url}"))
            with self.assertRaisesRegex(capture.CaptureTimeout, err_code):
                await capture.observe(page, TEST_CONFIG.url, False, None)

        # Non-timeout BrowserError keeps only Chromium error code (redacts URL)
        page = FakePage(
            goto_exc=BrowserError(f"Page.goto: net::ERR_NAME_NOT_RESOLVED at {private_url}")
        )
        with self.assertRaises(RuntimeError) as ctx:
            await capture.observe(page, TEST_CONFIG.url, False, None)
        self.assertEqual(str(ctx.exception), "net::ERR_NAME_NOT_RESOLVED")
        self.assertNotIn("example.test", str(ctx.exception))

        # Page close / crash raises RuntimeError and removes listeners
        for event_name in ("close", "crash"):
            page = FakePage(emit_event=event_name)
            with self.assertRaisesRegex(RuntimeError, "关闭或崩溃"):
                await capture.observe(page, TEST_CONFIG.url, False, None)
            self.assertFalse(page.listeners)

    async def test_timeout_retry_succeeds_on_second_attempt_and_manual_skips_retry(self):
        # First attempt times out, second attempt succeeds -> exit 0 and consecutive_failures == 0
        side_effects = [capture.CaptureTimeout("first timeout"), Reading("85.5", "$.c_gpa")]
        with patch.object(watcher, "capture", AsyncMock(side_effect=side_effects)) as mock_cap, patch.object(
            asyncio, "sleep", new_callable=AsyncMock
        ) as mock_sleep, patch.object(watcher, "now", return_value=BASE_TIME):
            code = await watcher.check(TEST_CONFIG, self.directory, self.client, manual=False)

        self.assertEqual(code, 0)
        self.assertEqual(mock_cap.await_count, 2)
        mock_sleep.assert_awaited_once_with(30)
        state = State.read(self.state_path)
        self.assertEqual(state.last_c_gpa, "85.5")
        self.assertEqual(state.consecutive_failures, 0)

        # Manual mode must NOT sleep/retry on CaptureTimeout
        with patch.object(
            watcher, "capture", AsyncMock(side_effect=capture.CaptureTimeout("manual timeout"))
        ) as mock_cap, patch.object(asyncio, "sleep", new_callable=AsyncMock) as mock_sleep, patch.object(
            watcher, "now", return_value=BASE_TIME + timedelta(minutes=5)
        ):
            code = await watcher.check(TEST_CONFIG, self.directory, self.client, manual=True)

        self.assertEqual(code, 1)
        self.assertEqual(mock_cap.await_count, 1)
        mock_sleep.assert_not_awaited()

    def test_browser_summary_redacts_unknown_errors_and_classifies_known_ones(self):
        self.assertIn(
            "找不到 Chromium",
            watcher.browser_summary(BrowserError("Executable doesn't exist at /x")),
        )
        self.assertIn(
            "图形桌面",
            watcher.browser_summary(BrowserError("Missing X server or $DISPLAY")),
        )
        self.assertIn("超时", watcher.browser_summary(BrowserTimeout("Navigation timeout")))
        generic = watcher.browser_summary(BrowserError("sensitive-secret-detail"))
        self.assertNotIn("sensitive-secret-detail", generic)
        self.assertIn("Error", generic)

    def test_notify_client_handler_chain_redirects_timeout_and_status_validation(self):
        from notify import NoRedirect

        received = []
        mode = {"behavior": "sent"}

        class StubHTTPHandler(HTTPHandler):
            def http_open(self, req):
                body = json.loads(req.data.decode("utf-8")) if req.data else {}
                received.append((req.full_url, req.get_header("X-notify-key"), body))
                behavior = mode["behavior"]
                headers = Message()
                headers["Content-Type"] = "application/json"

                def make_resp(data, code, msg):
                    resp = addinfourl(io.BytesIO(data), headers, req.full_url, code=code)
                    resp.msg = msg
                    return resp

                if behavior in ("sent", "partial", "suppressed"):
                    payload = json.dumps({"status": behavior, "log_id": 42}).encode("utf-8")
                    return make_resp(payload, 200, "OK")
                if behavior == "redirect":
                    headers["Location"] = make_url("127.0.0.1:8000", "/leaked-target", scheme="http")
                    return make_resp(b"", 302, "Found")
                if behavior == "bad_status":
                    return make_resp(b'{"status":"failed"}', 200, "OK")
                if behavior == "http_401":
                    return make_resp(b'{"detail":"unauthorized"}', 401, "Unauthorized")
                raise AssertionError(f"unexpected behavior: {behavior}")

        # Verify production opener configures NoRedirect and disables env proxies
        with patch.dict(os.environ, {"HTTP_PROXY": make_url("example.test", "/", scheme="http")}):
            client = NotifyClient(TEST_CONFIG)
        self.assertTrue(any(isinstance(h, NoRedirect) for h in client.opener.handlers))
        self.assertFalse(any(isinstance(h, ProxyHandler) for h in client.opener.handlers))
        # Swap in zero-socket handler while preserving real NoRedirect + HTTPErrorProcessor chain
        client.opener = build_opener(ProxyHandler({}), NoRedirect(), StubHTTPHandler())

        # Accepted statuses: sent, partial, suppressed
        for status in ("sent", "partial", "suppressed"):
            mode["behavior"] = status
            client.send({"level": "info", "title": f"t-{status}", "body": "ok"})
        self.assertEqual(len(received), 3)
        self.assertTrue(all(key == "test-only-key" for _, key, _ in received))
        self.assertTrue(all(body["source"] == "myplan-watcher" for _, _, body in received))

        # Redirect must be rejected by NoRedirect without following to /leaked-target
        mode["behavior"] = "redirect"
        with self.assertRaises(HTTPError) as ctx:
            client.send({"level": "info", "title": "redir", "body": "no"})
        self.assertEqual(ctx.exception.code, 302)
        self.assertFalse(any("/leaked-target" in url for url, _, _ in received))

        # Unrecognized status must raise ValueError
        mode["behavior"] = "bad_status"
        with self.assertRaisesRegex(ValueError, "未确认投递"):
            client.send({"level": "info", "title": "bad", "body": "no"})

        # HTTP 401 stops delivery loop immediately (does not send subsequent queued items)
        mode["behavior"] = "http_401"
        before_count = len(received)
        state = State()
        state.queue("critical", "evt-1", "body-1", BASE_TIME)
        state.queue("info", "evt-2", "body-2", BASE_TIME)
        ok = state.deliver(self.state_path, client, lambda: BASE_TIME)
        self.assertFalse(ok)
        self.assertEqual(len(received) - before_count, 1)
        self.assertEqual(len(State.read(self.state_path).pending), 2)

        # Timeout preserves all pending items for later replay
        timeout_client = Mock()
        timeout_client.send.side_effect = URLError(TimeoutError("timed out"))
        ok = state.deliver(self.state_path, timeout_client, lambda: BASE_TIME)
        self.assertFalse(ok)
        self.assertEqual(len(State.read(self.state_path).pending), 2)


class StateRecoveryTests(IsolatedWatcherTestCase):
    def test_state_recovery_after_restart_and_legacy_migration(self):
        legacy_payload = {
            "last_c_gpa": "78.5",
            "last_json_path": "$.c_gpa",
            "last_checked_at": "2026-12-04T08:00:00+11:00",
            "last_success_at": "2026-12-04T08:00:00+11:00",
            "last_heartbeat_date": "2026-12-04",
            "auth_status": "ok",
            "consecutive_failures": 0,
            "history": [],
            "pending": [
                {"heartbeat": "2026-12-04", "event": {"level": "info", "title": "old-daily"}},
                {"event": {"level": "info", "title": "old-hb", "bark_id": "myplan-heartbeat"}},
            ],
            "cooldowns": {"myplan-runtime-error": 12345.0},
        }
        self.state_path.write_text(json.dumps(legacy_payload), encoding="utf-8")

        restored = State.read(self.state_path)
        self.assertEqual(restored.last_c_gpa, "78.5")
        self.assertEqual(restored.cooldowns, {"myplan-runtime-error": 12345.0})

        # On next success, empty history backfills prior observation and replaces both old heartbeats
        restored.success(Reading("78.5", "$.c_gpa"), BASE_TIME, TEST_CONFIG)
        self.assertEqual(len(restored.history), 2)
        self.assertEqual(
            restored.history[0],
            {"at": "2026-12-04T08:00:00+11:00", "value": "78.5"},
        )
        self.assertEqual(len(restored.pending), 1)
        self.assertEqual(restored.pending[0]["event"]["bark_id"], "myplan-heartbeat")

    def test_corrupt_or_fallback_state_recovery_in_cadence(self):
        # Missing state file -> None
        self.assertIsNone(cadence.last_run_at(self.state_path))

        # Corrupt JSON -> None
        self.state_path.write_text("{not valid json", encoding="utf-8")
        self.assertIsNone(cadence.last_run_at(self.state_path))

        # Fallback chain: last_attempt_at -> last_success_at -> history[-1].at
        self.state_path.write_text(
            json.dumps({"last_attempt_at": "2026-12-05T08:15:00+11:00"}), encoding="utf-8"
        )
        self.assertEqual(
            cadence.last_run_at(self.state_path),
            datetime.fromisoformat("2026-12-05T08:15:00+11:00"),
        )

        self.state_path.write_text(
            json.dumps({"last_success_at": "2026-12-05T08:20:00+11:00"}), encoding="utf-8"
        )
        self.assertEqual(
            cadence.last_run_at(self.state_path),
            datetime.fromisoformat("2026-12-05T08:20:00+11:00"),
        )

        # Naive timestamp in history defaults to Sydney timezone
        self.state_path.write_text(
            json.dumps({"history": [{"at": "2026-12-05T08:30:00", "value": 80}]}),
            encoding="utf-8",
        )
        self.assertEqual(
            cadence.last_run_at(self.state_path),
            datetime(2026, 12, 5, 8, 30, tzinfo=SYDNEY),
        )

    def test_config_load_offline_validation_and_env_precedence(self):
        env_file = self.directory / ".env"
        env_file.write_text(
            "NOTIFY_API_KEY=from-dotenv\nHEADLESS=false\nCWAM_CHANGE_BARK_LEVEL=timeSensitive\n",
            encoding="utf-8",
        )

        with patch.object(watcher_config, "HERE", self.directory):
            # Process env overrides .env
            with patch.dict(
                os.environ, {"NOTIFY_API_KEY": "from-env", "HEADLESS": "true"}, clear=True
            ):
                cfg = watcher_config.load()
                self.assertEqual(cfg.api_key, "from-env")
                self.assertTrue(cfg.headless)
                self.assertEqual(cfg.change_bark_level, "timeSensitive")

            # Reject non-loopback NOTIFY_URL
            with patch.dict(
                os.environ,
                {
                    "NOTIFY_API_KEY": "k",
                    "NOTIFY_URL": make_url("example.test", "/api/v1/notify"),
                },
                clear=True,
            ), self.assertRaisesRegex(ValueError, "回环地址"):
                watcher_config.load()

            # Reject invalid HEADLESS
            with patch.dict(
                os.environ, {"NOTIFY_API_KEY": "k", "HEADLESS": "maybe"}, clear=True
            ), self.assertRaisesRegex(ValueError, "HEADLESS"):
                watcher_config.load()

            # Reject invalid CWAM_CHANGE_BARK_LEVEL
            with patch.dict(
                os.environ,
                {"NOTIFY_API_KEY": "k", "CWAM_CHANGE_BARK_LEVEL": "passive"},
                clear=True,
            ), self.assertRaisesRegex(ValueError, "CWAM_CHANGE_BARK_LEVEL"):
                watcher_config.load()

            # Reject missing NOTIFY_API_KEY
            empty_dir = self.directory / "empty"
            empty_dir.mkdir()
            with patch.object(watcher_config, "HERE", empty_dir), patch.dict(
                os.environ, {}, clear=True
            ), self.assertRaisesRegex(ValueError, "NOTIFY_API_KEY"):
                watcher_config.load()


class FileLockTests(IsolatedWatcherTestCase):
    async def test_cross_process_file_lock_returns_exit_75_and_recovers_after_release(self):
        lock_file = self.directory / "watcher.lock"
        holder_script = (
            "import fcntl, sys; "
            "f = open(sys.argv[1], 'a'); "
            "fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB); "
            "print('LOCKED', flush=True); "
            "sys.stdin.readline()"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", holder_script, str(lock_file)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            ready = proc.stdout.readline().strip()
            self.assertEqual(ready, "LOCKED")

            # Direct lock acquisition raises Busy
            with self.assertRaises(Busy):
                with locked(self.directory):
                    pass

            # watcher.run(daemon=False) maps Busy to exit code 75 without invoking capture
            mock_capture = AsyncMock()
            with patch.object(watcher, "load", return_value=TEST_CONFIG), patch.object(
                watcher, "DATA", self.directory
            ), patch.object(watcher, "capture", mock_capture):
                code = await watcher.run(daemon=False, manual=False)
            self.assertEqual(code, 75)
            mock_capture.assert_not_awaited()
        finally:
            proc.stdin.write("release\n")
            proc.stdin.flush()
            proc.wait(timeout=5)
            proc.stdin.close()
            proc.stdout.close()
            proc.stderr.close()

        # After child releases lock, watcher.run succeeds normally
        fake_client = Mock()
        with patch.object(watcher, "load", return_value=TEST_CONFIG), patch.object(
            watcher, "DATA", self.directory
        ), patch.object(watcher, "NotifyClient", return_value=fake_client), patch.object(
            watcher, "capture", AsyncMock(return_value=Reading("86.0", "$.c_gpa"))
        ), patch.object(watcher, "now", return_value=BASE_TIME):
            code = await watcher.run(daemon=False, manual=False)
        self.assertEqual(code, 0)
        self.assertEqual(State.read(self.state_path).last_c_gpa, "86.0")

    def test_lock_released_on_exception(self):
        with self.assertRaises(RuntimeError):
            with locked(self.directory):
                raise RuntimeError("boom")
        # Must be acquirable immediately after exception
        with locked(self.directory):
            pass


class BackoffAndCadenceTests(IsolatedWatcherTestCase):
    async def test_runtime_error_threshold_cooldown_window_and_reset_on_success(self):
        fail_page = FakePage(goto_exc=BrowserError("net::ERR_CONNECTION_RESET"))
        # Failures 1 & 2: no runtime-error alert yet
        for idx in (1, 2):
            await self.run_check(fail_page, BASE_TIME + timedelta(minutes=10 * idx))
        self.assertEqual(self.sent_events(), [])
        self.assertEqual(State.read(self.state_path).consecutive_failures, 2)

        # Failure 3: triggers myplan-runtime-error with 4h (14400s) cooldown
        t3 = BASE_TIME + timedelta(minutes=30)
        await self.run_check(fail_page, t3)
        self.assertEqual(len(self.sent_events()), 1)
        alert = self.sent_events()[0]
        self.assertEqual(alert["dedup_key"], "myplan-runtime-error")
        self.assertEqual(alert["cooldown_sec"], 14400)
        self.assertIn("连续失败 3 次", alert["body"])

        # Failure 4 within 4h cooldown -> suppressed
        await self.run_check(fail_page, t3 + timedelta(hours=3, minutes=59))
        self.assertEqual(len(self.sent_events()), 1)
        self.assertEqual(State.read(self.state_path).consecutive_failures, 4)

        # Failure 5 after 4h cooldown -> sent again
        t5 = t3 + timedelta(hours=4)
        await self.run_check(fail_page, t5)
        self.assertEqual(len(self.sent_events()), 2)
        self.assertIn("连续失败 5 次", self.sent_events()[1]["body"])

        # Success resets consecutive_failures to 0
        await self.run_check(FakePage([make_reply({"c_gpa": 84.5})]), t5 + timedelta(minutes=10))
        self.assertEqual(State.read(self.state_path).consecutive_failures, 0)

    async def test_daemon_backoff_jitter_busy_skip_and_graceful_cancel(self):
        cadence.set_interval_minutes(30)  # base_seconds = 1800, jitter = 144
        sleeps = []
        calls = 0

        async def fake_check(config, directory, client, manual):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise Busy("locked by manual_login")
            return 0

        async def fake_sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) >= 2:
                raise asyncio.CancelledError

        with patch.object(watcher, "load", return_value=TEST_CONFIG), patch.object(
            watcher, "DATA", self.directory
        ), patch.object(watcher, "NotifyClient", return_value=self.client), patch.object(
            watcher, "check", fake_check
        ), patch.object(asyncio, "sleep", fake_sleep):
            code = await watcher.run(daemon=True, manual=False)

        self.assertEqual(code, 0)
        self.assertEqual(calls, 2)
        self.assertEqual(len(sleeps), 2)
        for sec in sleeps:
            self.assertGreaterEqual(sec, 1800 - 144 - 1)
            self.assertLessEqual(sec, 1800 + 144 + 1)

        # Cadence read error falls back to 3600s +/- [180, 300]
        fallback_sleeps = []

        async def stop_first_sleep(seconds):
            fallback_sleeps.append(seconds)
            raise asyncio.CancelledError

        with patch.object(watcher, "load", return_value=TEST_CONFIG), patch.object(
            watcher, "DATA", self.directory
        ), patch.object(watcher, "NotifyClient", return_value=self.client), patch.object(
            watcher, "check", AsyncMock(return_value=0)
        ), patch.object(cadence, "get_interval_minutes", side_effect=OSError("db locked")), patch.object(
            asyncio, "sleep", stop_first_sleep
        ):
            code = await watcher.run(daemon=True, manual=False)

        self.assertEqual(code, 0)
        self.assertEqual(len(fallback_sleeps), 1)
        self.assertGreaterEqual(fallback_sleeps[0], 3600 - 300 - 1)
        self.assertLessEqual(fallback_sleeps[0], 3600 + 300 + 1)

    def test_cadence_interval_clamping_jitter_tolerance_and_all_disabled(self):
        self.assertEqual(cadence.set_interval_minutes(1), cadence.MIN_INTERVAL_MINUTES)
        self.assertEqual(cadence.get_interval_minutes(), 5)
        self.assertEqual(cadence.set_interval_minutes(99999), cadence.MAX_INTERVAL_MINUTES)
        self.assertEqual(cadence.get_interval_minutes(), 1440)

        # 60s jitter tolerance boundary: interval = 30m -> due at 29m00s, not due at 28m59s
        cadence.set_interval_minutes(30)
        self.state_path.write_text(
            json.dumps({"last_checked_at": "2026-12-05T10:00:00+11:00"}), encoding="utf-8"
        )
        self.assertFalse(cadence.should_run_at(datetime.fromisoformat("2026-12-05T10:28:59+11:00")))
        self.assertTrue(cadence.should_run_at(datetime.fromisoformat("2026-12-05T10:29:00+11:00")))

        # Near end of 2026 T3 window (2026-12-17): next candidate falls outside -> jumps to 2027 U1
        self.state_path.write_text(
            json.dumps({"last_checked_at": "2026-12-17T23:50:00+11:00"}), encoding="utf-8"
        )
        self.assertEqual(
            cadence.next_run_at(datetime.fromisoformat("2026-12-17T23:55:00+11:00")),
            datetime.fromisoformat("2027-02-06T00:00:00+11:00"),
        )

        # Disabling all windows makes term_at and next_run_at return None
        with closing(cadence.connect()) as db, db:
            db.execute("UPDATE windows SET enabled = 0")
        self.assertIsNone(cadence.term_at(BASE_TIME))
        self.assertIsNone(cadence.next_run_at(BASE_TIME))
        self.assertFalse(cadence.should_run_at(BASE_TIME))


if __name__ == "__main__":
    unittest.main()
