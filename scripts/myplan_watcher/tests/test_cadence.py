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
        with tempfile.TemporaryDirectory() as folder, patch.object(cadence, "DB", Path(folder)/"windows.db"):
            def term(day):
                return cadence.term_at(datetime.fromisoformat(day).replace(tzinfo=cadence.SYDNEY))
            self.assertIsNone(term("2027-04-29"))
            self.assertEqual(term("2027-04-30"), "2027 T1")
            self.assertEqual(term("2027-05-20T23:59"), "2027 T1")
            self.assertIsNone(term("2027-05-21"))
            with closing(cadence.connect()) as db, db:
                db.execute("UPDATE windows SET enabled=0 WHERE term='2027 T1'")
            self.assertIsNone(term("2027-04-30"))
