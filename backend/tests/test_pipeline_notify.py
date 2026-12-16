"""No network, real devices or production settings."""
import io
import os
import unittest
from unittest.mock import patch

from scripts import pipeline_notify as notify


class PipelineTests(unittest.TestCase):
    def invoke(self, *args, key="dummy-device"):
        with patch.dict(os.environ, {"BARK_DEVICE_KEY": key}, clear=True), \
                patch("sys.argv", ["notify", *args]), patch("sys.stderr", new_callable=io.StringIO) as log:
            code = notify.main()
            self.assertNotIn("dummy-device", log.getvalue())
            return code

    @patch.object(notify, "push", return_value=True)
    def test_ci_success(self, push):
        self.assertEqual(self.invoke("ci", "success", "123456789", "28 tests", "--url", "https://example.org"), 0)
        payload = push.call_args.args[2]
        self.assertEqual(payload["level"], "passive")
        self.assertEqual(payload["url"], "https://example.org")
        self.assertIn("12345678", payload["body"])

    @patch("dotenv.load_dotenv")
    @patch.object(notify, "push", return_value=True)
    def test_deploy_failure(self, push, load):
        self.assertEqual(self.invoke("deploy", "failure", "abc1234", "同步数据库"), 0)
        load.assert_called_once()
        payload = push.call_args.args[2]
        self.assertEqual(payload["level"], "timeSensitive")
        self.assertIn("同步数据库", payload["body"])

    @patch.object(notify, "push")
    def test_missing_key(self, push):
        self.assertEqual(self.invoke("ci", "success", "abc", "ok", key=""), 2)
        push.assert_not_called()

    @patch.object(notify, "push", side_effect=TimeoutError("dummy-device"))
    def test_safe_timeout(self, push):
        self.assertEqual(self.invoke("ci", "failure", "abc", "test"), 1)

    @patch("http.client.HTTPSConnection")
    def test_provider_rejection_and_no_redirect(self, conn):
        response = conn.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"code":400}'
        self.assertFalse(notify.push("https://example.org", "dummy", {}))
        response.read.return_value = b'{"code":200}'
        self.assertTrue(notify.push("https://example.org", "dummy", {}))
        response.status = 307
        self.assertFalse(notify.push("https://example.org", "dummy", {}))
        self.assertEqual(conn.call_count, 3)
        with self.assertRaises(ValueError):
            notify.push("http://example.org", "dummy", {})
