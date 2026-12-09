import asyncio
import unittest
from datetime import datetime, timedelta, timezone

from backend.app.services.scheduler import PortalScheduler


class PortalSchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def test_reschedule_wakes_immediately_and_avoids_busy_loop(self):
        base = datetime(2026, 12, 9, 4, 0, 0, tzinfo=timezone.utc)
        triggered = []
        target_next = {"at": base + timedelta(hours=1)}

        def fake_trigger(unit: str):
            triggered.append(unit)
            return True, "triggered"

        scheduler = PortalScheduler(trigger_fn=fake_trigger, clock=lambda: base)
        scheduler.register(
            name="cwam",
            unit="myplan-watcher.service",
            compute_next_run=lambda _now: target_next["at"],
            in_flight_grace_sec=90,
        )
        scheduler.start()
        try:
            await asyncio.sleep(0.05)
            self.assertEqual(triggered, [])

            # Simulate user shortening frequency so job becomes due immediately
            target_next["at"] = base
            scheduler.reschedule("cwam")
            await asyncio.sleep(0.05)
            # Triggered exactly once, then held by in_flight_grace_sec (no busy loop)
            self.assertEqual(triggered, ["myplan-watcher.service"])

            status = scheduler.get_job_status("cwam")
            self.assertIsNotNone(status)
            self.assertTrue(status["last_trigger_ok"])
            self.assertEqual(status["unit"], "myplan-watcher.service")
        finally:
            await scheduler.stop()

    async def test_none_next_run_sleeps_until_rescheduled(self):
        base = datetime(2026, 12, 9, 4, 0, 0, tzinfo=timezone.utc)
        triggered = []
        state = {"next": None}

        scheduler = PortalScheduler(
            trigger_fn=lambda unit: (triggered.append(unit) or True, "triggered"),
            clock=lambda: base,
        )
        scheduler.register(
            name="cwam",
            unit="myplan-watcher.service",
            compute_next_run=lambda _now: state["next"],
        )
        scheduler.start()
        try:
            await asyncio.sleep(0.05)
            self.assertEqual(triggered, [])
            self.assertIsNone(scheduler.get_job_status("cwam")["next_run_at"])

            state["next"] = base
            scheduler.reschedule("cwam")
            await asyncio.sleep(0.05)
            self.assertEqual(triggered, ["myplan-watcher.service"])
        finally:
            await scheduler.stop()
