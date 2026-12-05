"""Hourly polling windows, inclusive of both Sydney calendar dates."""
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

SYDNEY = ZoneInfo("Australia/Sydney")
DB = Path(__file__).resolve().parents[2] / "data/myplan_watcher/windows.db"
DEFAULTS = [
    ("2026 U1", "2026-02-07", "2026-02-16"), ("2026 T1", "2026-05-01", "2026-05-21"),
    ("2026 T2", "2026-08-14", "2026-09-03"), ("2026 T3", "2026-11-27", "2026-12-17"),
    ("2027 U1", "2027-02-06", "2027-02-15"), ("2027 T1", "2027-04-30", "2027-05-20"),
    ("2027 T2", "2027-08-13", "2027-09-02"), ("2027 T3", "2027-11-26", "2027-12-16"),
]


def connect():
    DB.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='windows'").fetchone():
            db.execute("CREATE TABLE windows (id INTEGER PRIMARY KEY, term TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1)")
            db.executemany("INSERT INTO windows(term,start,end) VALUES(?,?,?)", DEFAULTS)
    return db


def term_at(stamp):
    day = stamp.astimezone(SYDNEY).date().isoformat()
    with closing(connect()) as db:
        row = db.execute("SELECT term FROM windows WHERE enabled AND ? BETWEEN start AND end ORDER BY start DESC,id DESC LIMIT 1", (day,)).fetchone()
    return row["term"] if row else None


if __name__ == "__main__":
    raise SystemExit(0 if term_at(datetime.now(SYDNEY)) else 1)
