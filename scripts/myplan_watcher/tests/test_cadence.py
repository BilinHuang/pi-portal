import json
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cadence


class WindowTests(unittest.TestCase):
    def test_calendar_edits_and_inclusive_boundaries(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(cadence, "DB", Path(folder) / "windows.db"):
            def term(day):
                return cadence.term_at(datetime.fromisoformat(day).replace(tzinfo=cadence.SYDNEY))
            self.assertIsNone(term("2027-04-29"))
            self.assertEqual(term("2027-04-30"), "2027 T1")
            self.assertEqual(term("2027-05-20T23:59"), "2027 T1")
            self.assertIsNone(term("2027-05-21"))
            with closing(cadence.connect()) as db, db:
                db.execute("UPDATE windows SET enabled=0 WHERE term='2027 T1'")
            self.assertIsNone(term("2027-04-30"))

    def test_should_run_and_next_run_respect_last_checked_at_and_interval(self):
        with tempfile.TemporaryDirectory() as folder:
            db_path = Path(folder) / "windows.db"
            state_path = Path(folder) / "state.json"
            with patch.object(cadence, "DB", db_path), patch.object(cadence, "STATE_FILE", state_path):
                cadence.set_interval_minutes(30)
                # Write only last_checked_at (e.g., failed attempt where last_success_at is older)
                state_path.write_text(json.dumps({
                    "last_checked_at": "2026-12-09T14:00:00+11:00",
                    "last_success_at": "2026-12-09T12:00:00+11:00",
                }), encoding="utf-8")

                now_1410 = datetime.fromisoformat("2026-12-09T14:10:00+11:00")
                self.assertFalse(cadence.should_run_at(now_1410))
                self.assertEqual(
                    cadence.next_run_at(now_1410),
                    datetime.fromisoformat("2026-12-09T14:30:00+11:00"),
                )

                # Shortening interval to 15m makes 14:16 immediately due
                cadence.set_interval_minutes(15)
                now_1416 = datetime.fromisoformat("2026-12-09T14:16:00+11:00")
                self.assertTrue(cadence.should_run_at(now_1416))
                self.assertEqual(cadence.next_run_at(now_1416), now_1416)

                # Outside any window jumps to next enabled window start at 00:00 Sydney
                outside = datetime.fromisoformat("2026-12-20T10:00:00+11:00")
                self.assertFalse(cadence.should_run_at(outside))
                self.assertEqual(
                    cadence.next_run_at(outside),
                    datetime.fromisoformat("2027-02-06T00:00:00+11:00"),
                )
