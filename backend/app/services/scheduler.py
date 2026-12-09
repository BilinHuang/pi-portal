"""Lightweight in-process central scheduler that wakes systemd oneshot services on time."""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, Optional, Tuple

logger = logging.getLogger("portal.scheduler")

NextRunFn = Callable[[datetime], Optional[datetime]]
TriggerFn = Callable[[str], Tuple[bool, str]]


def start_systemd_unit(unit: str) -> Tuple[bool, str]:
    """Start a systemd unit asynchronously without blocking on completion."""
    if not shutil.which("systemctl"):
        return False, "non_systemd"

    commands = []
    if os.geteuid() != 0 and shutil.which("sudo"):
        commands.append(["sudo", "-n", "systemctl", "start", "--no-block", unit])
    commands.append(["systemctl", "start", "--no-block", unit])

    last_err = "systemctl failed"
    for cmd in commands:
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            if res.returncode == 0:
                return True, "triggered"
            last_err = (res.stderr or res.stdout or last_err).strip()[:200]
        except Exception as exc:
            last_err = str(exc)[:200]
    return False, last_err


@dataclass
class ScheduledJob:
    name: str
    unit: str
    compute_next_run: NextRunFn
    in_flight_grace_sec: int = 90
    error_backoff_sec: int = 300
    next_run_at: Optional[datetime] = None
    last_triggered_at: Optional[datetime] = None
    last_trigger_ok: Optional[bool] = None
    last_trigger_detail: str = ""
    cooldown_until: Optional[datetime] = field(default=None, repr=False)


class PortalScheduler:
    """Single-coroutine scheduler sleeping until the earliest registered job is due."""

    def __init__(
        self,
        trigger_fn: TriggerFn = start_systemd_unit,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._trigger_fn = trigger_fn
        self._clock = clock
        self._jobs: Dict[str, ScheduledJob] = {}
        self._task: Optional[asyncio.Task] = None
        self._wakeup: Optional[asyncio.Event] = None
        self._running = False

    def register(
        self,
        name: str,
        unit: str,
        compute_next_run: NextRunFn,
        *,
        in_flight_grace_sec: int = 90,
        error_backoff_sec: int = 300,
    ) -> None:
        self._jobs[name] = ScheduledJob(
            name=name,
            unit=unit,
            compute_next_run=compute_next_run,
            in_flight_grace_sec=in_flight_grace_sec,
            error_backoff_sec=error_backoff_sec,
        )
        self.reschedule(name)

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._wakeup = asyncio.Event()
        self._task = asyncio.create_task(self._loop(), name="portal-scheduler")
        logger.info("Portal scheduler started with %d job(s)", len(self._jobs))

    async def stop(self) -> None:
        self._running = False
        if self._wakeup is not None:
            self._wakeup.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self._wakeup = None
        logger.info("Portal scheduler stopped")

    def reschedule(self, name: Optional[str] = None) -> None:
        """Clear cooldowns (if targeted) and wake the scheduler loop immediately."""
        if name and name in self._jobs:
            # Keep in-flight grace only if it was just triggered successfully; clear error backoff
            job = self._jobs[name]
            if job.last_trigger_ok is False:
                job.cooldown_until = None
        if self._wakeup is not None:
            self._wakeup.set()

    def _effective_next_run(self, job: ScheduledJob, now: datetime) -> Optional[datetime]:
        try:
            computed = job.compute_next_run(now)
        except Exception as exc:
            logger.warning("Scheduler failed to compute next_run for %s: %s", job.name, exc)
            return now + timedelta(seconds=job.error_backoff_sec)

        job.next_run_at = computed
        if computed is None:
            return None
        if job.cooldown_until is not None and job.cooldown_until > computed:
            return job.cooldown_until
        return computed

    async def _trigger_job(self, job: ScheduledJob, now: datetime) -> None:
        ok, detail = await asyncio.to_thread(self._trigger_fn, job.unit)
        job.last_triggered_at = now
        job.last_trigger_ok = ok
        job.last_trigger_detail = detail

        if ok:
            logger.info("Triggered %s (%s)", job.name, job.unit)
            job.cooldown_until = now + timedelta(seconds=job.in_flight_grace_sec)
        elif detail == "non_systemd":
            logger.debug("Skipping %s (%s): non-systemd environment", job.name, job.unit)
            job.cooldown_until = now + timedelta(seconds=max(job.error_backoff_sec, 3600))
        else:
            logger.warning("Failed to trigger %s (%s): %s", job.name, job.unit, detail)
            job.cooldown_until = now + timedelta(seconds=job.error_backoff_sec)

    async def _loop(self) -> None:
        assert self._wakeup is not None
        while self._running:
            self._wakeup.clear()
            now = self._clock()
            earliest: Optional[Tuple[datetime, ScheduledJob]] = None

            for job in list(self._jobs.values()):
                due_at = self._effective_next_run(job, now)
                if due_at is None:
                    continue
                if earliest is None or due_at < earliest[0]:
                    earliest = (due_at, job)

            if earliest is None:
                await self._wakeup.wait()
                continue

            due_at, job = earliest
            delay = (due_at - now).total_seconds()
            if delay <= 0.5:
                # Re-check whether the real compute_next_run is still due (cooldown may have just expired)
                real_next = job.compute_next_run(now)
                job.next_run_at = real_next
                if real_next is not None and (real_next - now).total_seconds() <= 0.5:
                    await self._trigger_job(job, now)
                else:
                    job.cooldown_until = None
                continue

            try:
                await asyncio.wait_for(self._wakeup.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    def get_job_status(self, name: str) -> Optional[dict]:
        job = self._jobs.get(name)
        if not job:
            return None
        now = self._clock()
        try:
            next_dt = job.compute_next_run(now)
            job.next_run_at = next_dt
        except Exception:
            next_dt = job.next_run_at
        return {
            "name": job.name,
            "unit": job.unit,
            "running": self._running,
            "next_run_at": next_dt.isoformat(timespec="seconds") if next_dt else None,
            "last_triggered_at": (
                job.last_triggered_at.isoformat(timespec="seconds") if job.last_triggered_at else None
            ),
            "last_trigger_ok": job.last_trigger_ok,
            "last_trigger_detail": job.last_trigger_detail,
        }


portal_scheduler = PortalScheduler()
