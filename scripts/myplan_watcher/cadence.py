"""Sydney exam and result windows supplied for the 2026 academic year."""
from datetime import date, datetime, timedelta
from random import Random
from zoneinfo import ZoneInfo

SYDNEY = ZoneInfo("Australia/Sydney")
WINDOWS = [
    ("2026 U1", date(2026, 2, 7), date(2026, 2, 16)),
    ("2026 T1", date(2026, 5, 1), date(2026, 5, 21)),
    ("2026 T2", date(2026, 8, 14), date(2026, 9, 3)),
    ("2026 T3", date(2026, 11, 27), date(2026, 12, 17)),
]


def term_at(stamp):
    day = stamp.astimezone(SYDNEY).date()
    return next((term for term, start, end in WINDOWS if start <= day <= end), None)


def due(now, last_checked):
    if not last_checked or term_at(now):
        return True
    last = datetime.fromisoformat(last_checked)
    # Stable for every timer tick until the next actual check.
    return now >= last + timedelta(days=Random(last_checked).choice((12, 13, 15, 16)))


if __name__ == "__main__":
    from config import DATA
    from state import State

    raise SystemExit(0 if due(datetime.now(SYDNEY), State.read(DATA / "state.json").last_checked_at) else 1)
