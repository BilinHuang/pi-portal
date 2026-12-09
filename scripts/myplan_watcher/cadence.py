"""Configurable polling windows and check frequency, inclusive of both Sydney calendar dates."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

SYDNEY = ZoneInfo("Australia/Sydney")
DATA_DIR = Path(__file__).resolve().parents[2] / "data/myplan_watcher"
DB = DATA_DIR / "windows.db"
STATE_FILE = DATA_DIR / "state.json"
DEFAULT_INTERVAL_MINUTES = 60
MIN_INTERVAL_MINUTES = 5
MAX_INTERVAL_MINUTES = 1440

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
        db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute(
            "INSERT OR IGNORE INTO settings(key, value) VALUES('interval_minutes', ?)",
            (str(DEFAULT_INTERVAL_MINUTES),),
        )
    return db


def get_interval_minutes(db: Optional[sqlite3.Connection] = None) -> int:
    def _read(conn: sqlite3.Connection) -> int:
        row = conn.execute("SELECT value FROM settings WHERE key = 'interval_minutes'").fetchone()
        if row:
            try:
                val = int(row["value"])
                return max(MIN_INTERVAL_MINUTES, min(MAX_INTERVAL_MINUTES, val))
            except (TypeError, ValueError):
                pass
        return DEFAULT_INTERVAL_MINUTES

    if db is not None:
        return _read(db)
    with closing(connect()) as conn:
        return _read(conn)


def set_interval_minutes(minutes: int, db: Optional[sqlite3.Connection] = None) -> int:
    clamped = max(MIN_INTERVAL_MINUTES, min(MAX_INTERVAL_MINUTES, int(minutes)))

    def _write(conn: sqlite3.Connection) -> int:
        with conn:
            conn.execute(
                "INSERT INTO settings(key, value) VALUES('interval_minutes', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(clamped),),
            )
        return clamped

    if db is not None:
        return _write(db)
    with closing(connect()) as conn:
        return _write(conn)


def term_at(stamp):
    day = stamp.astimezone(SYDNEY).date().isoformat()
    with closing(connect()) as db:
        row = db.execute("SELECT term FROM windows WHERE enabled AND ? BETWEEN start AND end ORDER BY start DESC,id DESC LIMIT 1", (day,)).fetchone()
    return row["term"] if row else None


def last_run_at(state_path: Optional[Path] = None) -> Optional[datetime]:
    """Return the most recent check timestamp in Sydney time, or None if unavailable."""
    path = state_path or STATE_FILE
    if not path.exists():
        return None
    last_iso = None
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        last_iso = (
            state.get("last_checked_at")
            or state.get("last_attempt_at")
            or state.get("last_success_at")
        )
        if not last_iso and state.get("history"):
            last_iso = state["history"][-1].get("at")
    except Exception:
        return None
    if not last_iso:
        return None
    try:
        last_dt = datetime.fromisoformat(last_iso)
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=SYDNEY)
        return last_dt.astimezone(SYDNEY)
    except Exception:
        return None


def next_window_start_after(day_iso: str) -> Optional[datetime]:
    """Return 00:00 Sydney time of the earliest enabled window starting after day_iso."""
    with closing(connect()) as db:
        row = db.execute(
            "SELECT start FROM windows WHERE enabled AND start > ? ORDER BY start ASC, id ASC LIMIT 1",
            (day_iso,),
        ).fetchone()
    if not row:
        return None
    return datetime.fromisoformat(row["start"]).replace(tzinfo=SYDNEY)


def next_run_at(
    now: Optional[datetime] = None,
    state_path: Optional[Path] = None,
    last_run_override: Optional[datetime] = None,
) -> Optional[datetime]:
    """Compute the next Sydney timestamp when a check should run, or None if no window applies."""
    current = (now or datetime.now(SYDNEY)).astimezone(SYDNEY)
    interval = timedelta(minutes=get_interval_minutes())
    last_dt = last_run_override.astimezone(SYDNEY) if last_run_override else last_run_at(state_path)

    if term_at(current):
        if last_dt is None:
            return current
        candidate = last_dt + interval
        if candidate <= current:
            return current
        if term_at(candidate):
            return candidate
        return next_window_start_after(current.date().isoformat())

    upcoming = next_window_start_after(current.date().isoformat())
    if upcoming is None:
        return None
    if last_dt is not None and last_dt + interval > upcoming:
        candidate = last_dt + interval
        return candidate if term_at(candidate) else next_window_start_after(upcoming.date().isoformat())
    return upcoming


def should_run_at(stamp: datetime, state_path: Optional[Path] = None) -> bool:
    """Return True if stamp is inside an active window and the configured interval has elapsed."""
    if not term_at(stamp):
        return False

    interval_min = get_interval_minutes()
    last_dt = last_run_at(state_path)
    if last_dt is None:
        return True

    elapsed = stamp.astimezone(SYDNEY) - last_dt
    # Allow 60s tolerance for timer/scheduler jitter
    return elapsed >= timedelta(minutes=interval_min) - timedelta(seconds=60)


if __name__ == "__main__":
    raise SystemExit(0 if should_run_at(datetime.now(SYDNEY)) else 1)
