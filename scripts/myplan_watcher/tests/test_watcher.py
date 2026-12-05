import asyncio
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capture
import watcher
from config import Config
from extractor import FieldError, Reading, extract, normalized
from notify import NotifyClient
from state import Busy, SYDNEY, State, locked

START = datetime(2026, 12, 5, 7, tzinfo=SYDNEY)
CONFIG = Config("http://localhost/audit", True, None, "http://127.0.0.1:8000/api/v1/notify",
                "test-only")


def reply(value, status=200, url="https://example.test/api/GetAuditInfo?x=1", kind="fetch"):
    return SimpleNamespace(status=status, url=url, request=SimpleNamespace(resource_type=kind),
                           text=AsyncMock(return_value=json.dumps(value)))


class Page:
    def __init__(self, responses, final_url="https://example.test/audit"):
        self.responses = responses
        self.url = final_url
        self.listeners = {}

    def on(self, name, callback):
        self.listeners[name] = callback

    def remove_listener(self, name, callback):
        del self.listeners[name]

    async def goto(self, *args, **kwargs):
        for response in self.responses:
            self.listeners["response"](response)


class FieldTests(unittest.TestCase):
    def test_nested_and_numeric_forms(self):
        reading = extract({"a.b": [{"C_GPA": 5}, {"c_gpa": " 3.8500 "}]})
        self.assertEqual(reading, Reading(" 3.8500 ", '$["a.b"][1].c_gpa'))
        self.assertEqual(normalized(reading.value), normalized(3.85))
        self.assertEqual(normalized("  N/A "), "N/A")

    def test_missing_multiple_and_invalid(self):
        for data, pattern in [({"C_GPA": 1}, "匹配数=0"), ([{"c_gpa": 1}, {"c_gpa": 2}],
                               r"\$\[0\].c_gpa.*\$\[1\].c_gpa"),
                              ({"c_gpa": None}, "NoneType"), ({"c_gpa": False}, "bool")]:
            with self.subTest(data=data), self.assertRaisesRegex(FieldError, pattern):
                extract(data)


class CaptureTests(unittest.IsolatedAsyncioTestCase):
    async def test_audit_response_prefix(self):
        for prefix in (")]}',\n", ")\n]\n}',\r\n"):
            response = reply(None)
            response.text.return_value = prefix + json.dumps({"grades_summary": {"c_gpa": 1.25}})
            reading = await capture.observe(Page([response]), CONFIG.url, False, None)
            self.assertEqual(reading, Reading(1.25, "$.grades_summary.c_gpa"))

    async def test_network_filter(self):
        invalid = reply(None)
        invalid.text.return_value = "<html></html>"
        page = Page([reply({}, kind="document"), reply({}, url="https://example.test/?getauditinfo"),
                     reply({}, status=500), invalid, reply({"audit": {"c_gpa": 4}}, kind="xhr")])
        result = await capture.observe(page, CONFIG.url, False, None)
        self.assertEqual(result, Reading(4, "$.audit.c_gpa"))
        self.assertFalse(page.listeners)

    async def test_http_auth_and_final_host(self):
        for code in (401, 403):
            with self.assertRaises(capture.AuthExpired):
                await capture.observe(Page([reply({}, code)]), CONFIG.url, False, None)
        with patch.object(capture, "TIMEOUT", .01), self.assertRaises(capture.AuthExpired):
            await capture.observe(Page([], "https://adfs.unsw.edu.au/login"), CONFIG.url, False, None)
        self.assertIsNone(capture.sso_host("https://sso.unsw.edu.au.example.org/"))

    async def test_audit_document_access_denied_is_reported_without_timeout(self):
        for status in (401, 403):
            page = Page([])
            page.goto = AsyncMock(return_value=SimpleNamespace(status=status))
            with self.assertRaisesRegex(capture.AuthExpired, f"审计页面 HTTP {status}"):
                await capture.observe(page, CONFIG.url, False, None)
            self.assertFalse(page.listeners)

    async def test_manual_waits_through_login_and_invalid_replies(self):
        report = Mock()
        page = Page([reply({}, 401), reply({}), reply({"c_gpa": "4.0"})])
        result = await capture.observe(page, CONFIG.url, True, report)
        self.assertEqual(result.value, "4.0")
        self.assertEqual(report.call_count, 1)


class StateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.path = self.directory / "state.json"
        self.client = Mock()

    def events(self):
        return [call.args[0] for call in self.client.send.call_args_list]

    async def one(self, page, stamp=START, config=CONFIG):
        async def fake_capture(config, directory, manual, invalid):
            return await capture.observe(page, config.url, manual, invalid)
        with patch.object(watcher, "capture", fake_capture), patch.object(watcher, "now", return_value=stamp):
            return await watcher.check(config, self.directory, self.client)

    async def test_lifecycle_with_restart_and_cooldown(self):
        await self.one(Page([reply({"result": [{"c_gpa": 3.85}]})]))
        self.assertEqual(State.read(self.path).last_json_path, "$.result[0].c_gpa")
        await self.one(Page([reply({"c_gpa": "3.85"})]))
        await self.one(Page([reply({"c_gpa": "3.95"})]))
        with patch.object(capture, "TIMEOUT", .01):
            for _ in range(2):
                await self.one(Page([], "https://login.microsoftonline.com/signin"))
        self.assertEqual(State.read(self.path).auth_status, "expired")
        await self.one(Page([reply({"c_gpa": "3.950"})]))
        events = self.events()
        self.assertEqual([e["level"] for e in events],
                         ["info", "info", "critical", "info", "critical", "info", "info"])
        change, expired, recovered = events[2], events[4], events[5]
        self.assertEqual(change["title"], "🚨 CWAM 更新: 3.85 → 3.95")
        self.assertIn("+0.10", change["body"])
        self.assertIn(START.isoformat(), change["body"])
        self.assertEqual(change["dedup_key"], "myplan-cwam-3.95")
        self.assertEqual((change["bark_level"], change["bark_is_archive"]), ("critical", True))
        self.assertNotIn("bark_url", change)
        self.assertNotIn("bark_id", change)
        self.assertEqual((expired["dedup_key"], expired["cooldown_sec"], expired["bark_level"]),
                         ("myplan-auth-expired", 21600, "timeSensitive"))
        self.assertIn("恢复", recovered["title"])
        self.assertEqual(recovered["bark_level"], "passive")
        self.assertEqual([e["bark_group"] for e in [change, expired, recovered]], ["myplan-alert"] * 3)
        state = State.read(self.path)
        self.assertEqual((state.auth_status, state.consecutive_failures), ("ok", 0))

    async def test_schema_failures_preserve_baseline_and_runtime_threshold(self):
        await self.one(Page([reply({"c_gpa": 3})]))
        for data in [{}, [{"c_gpa": 1}, {"c_gpa": 2}], {}, {}]:
            await self.one(Page([reply(data)]))
        state = State.read(self.path)
        self.assertEqual(state.last_c_gpa, 3)
        self.assertEqual(state.consecutive_failures, 4)
        warnings = self.events()[1:]
        self.assertTrue(all(e["level"] == "warning" for e in warnings))
        self.assertIn("匹配数=0", warnings[0]["body"])
        self.assertIn("$[1].c_gpa", warnings[1]["body"])
        alarms = [e for e in warnings if e.get("dedup_key") == "myplan-runtime-error"]
        self.assertEqual([(e["cooldown_sec"], e["bark_level"], e["bark_group"]) for e in alarms],
                         [(14400, "active", "myplan-alert")])

    async def test_retry_once_and_count_per_check(self):
        with patch.object(watcher, "capture", side_effect=capture.CaptureTimeout("timeout")) as get, \
                patch.object(asyncio, "sleep", new_callable=AsyncMock) as sleep:
            code = await watcher.check(CONFIG, self.directory, self.client)
        self.assertEqual(code, 1)
        self.assertEqual(get.await_count, 2)
        sleep.assert_awaited_once_with(30)
        self.assertEqual(State.read(self.path).consecutive_failures, 1)

    async def test_heartbeat_delivery_and_outbox_replay(self):
        page = lambda value: Page([reply({"c_gpa": value})])
        await self.one(page("3"), START.replace(hour=8, minute=59))
        self.client.send.side_effect = OSError("offline")
        await self.one(page("4"), START.replace(hour=9))
        failed = State.read(self.path)
        self.assertEqual(failed.last_c_gpa, "4")
        self.assertEqual(len(failed.pending), 2)
        self.client.send.reset_mock(side_effect=True)
        for hour in [10, 14]:
            await self.one(page("4"), START.replace(hour=hour))
        await self.one(page("4"), (START + timedelta(days=1)).replace(hour=9))
        self.assertEqual([e["level"] for e in self.events()], ["critical", "info", "info", "info"])
        self.assertIn("10:00", self.events()[1]["title"])
        self.assertEqual(State.read(self.path).pending, [])

    async def test_heartbeat_and_change_from_persisted_state(self):
        def persisted_before_send(event):
            self.assertEqual(State.read(self.path).last_c_gpa, expected)

        self.client.send.side_effect = persisted_before_send
        expected = "83.00"
        await self.one(Page([reply({"c_gpa": expected})]))
        heartbeat, = self.events()
        self.assertEqual(heartbeat, {"level": "info", "title": "❤️07:00(cwam: 83.00)",
                         "body": "myPlan 运行正常 | 2026-12-05 07:00 AEDT",
                         "bark_level": "passive", "bark_id": "myplan-heartbeat", "bark_sound": "silence",
                         "bark_group": "myplan-heartbeat", "bark_is_archive": True})
        expected = 83
        await self.one(Page([reply({"c_gpa": expected})]), START + timedelta(minutes=60))
        self.assertEqual([e["bark_id"] for e in self.events()], ["myplan-heartbeat"] * 2)
        self.assertEqual(self.events()[-1]["title"], "❤️08:00(cwam: 83)")

        legacy = json.loads(self.path.read_text())
        legacy.update(last_c_gpa="82.5", last_heartbeat_date="2026-12-04",
                      pending=[{"heartbeat": "2026-12-04", "event": {"level": "info", "title": "旧心跳"}}])
        self.path.write_text(json.dumps(legacy))
        await self.one(Page([reply({"c_gpa": expected})]), config=replace(CONFIG, change_bark_level="timeSensitive"))
        change, latest = self.events()[2:]
        self.assertEqual(change["title"], "🚨 CWAM 更新: 82.5 → 83")
        self.assertEqual(change["bark_level"], "timeSensitive")
        self.assertEqual(latest["bark_id"], "myplan-heartbeat")
        self.assertEqual(State.read(self.path).pending, [])

    def test_cooldown_boundary_and_lock(self):
        path = self.directory / "nested"
        with locked(path), self.assertRaises(Busy), locked(path):
            pass
        state = State()
        for hours in [0, 5, 6]:
            stamp = START + timedelta(hours=hours)
            state.expired("401", stamp)
            state.deliver(self.path, self.client, lambda: stamp)
        self.assertEqual(len(self.events()), 2)

    async def test_broken_info_channel_does_not_block_critical(self):
        from urllib.error import HTTPError

        def send(event):
            if event["level"] == "info":
                raise HTTPError(CONFIG.notify_url, 503, "no channels", {}, None)

        self.client.send.side_effect = send
        await self.one(Page([reply({"c_gpa": 3})]))
        await self.one(Page([reply({"c_gpa": 4})]))
        self.assertEqual([e["level"] for e in self.events()], ["info", "critical", "info"])
        self.assertEqual([item["event"]["level"] for item in State.read(self.path).pending], ["info"])

    def test_atomic_failure_preserves_old_state(self):
        state = State(last_c_gpa="3")
        state.save(self.path)
        state.last_c_gpa = "4"
        with patch("state.os.replace", side_effect=OSError("disk")), self.assertRaises(OSError):
            state.save(self.path)
        self.assertEqual(State.read(self.path).last_c_gpa, "3")
        self.assertEqual(list(self.directory.iterdir()), [self.path])

    def test_notify_wire_contract(self):
        client = NotifyClient(CONFIG)
        client.opener = Mock()
        from io import BytesIO
        client.opener.open.return_value = BytesIO(b'{"status":"sent","log_id":1}')
        client.send(dict(level="critical", title="变动", body="3 -> 4", dedup_key="test"))
        request = client.opener.open.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("X-notify-key"), "test-only")
        self.assertEqual(json.loads(request.data), dict(source="myplan-watcher", level="critical",
                         title="变动", body="3 -> 4", dedup_key="test"))


if __name__ == "__main__":
    unittest.main()
