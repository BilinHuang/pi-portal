"""APScheduler + SQLite scheduled task engine with WeChat-first and 3-second Bark fallback."""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Callable, List, Optional, Union
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from apscheduler.jobstores.base import JobLookupError
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..database import SessionLocal
from ..models import ScheduledTask
from ..schemas import NotifyRequest
from .notify.providers import Bark
from .wxbot import WXBOT_TIMEOUT_SECONDS, send_wxbot_message

logger = logging.getLogger("portal.task_scheduler")

BARK_FALLBACK_TIMEOUT_SECONDS = 8.0
DEFAULT_TIMEZONE = "Australia/Sydney"


def resolve_timezone(timezone_name: Optional[str]) -> ZoneInfo:
    """Resolve an IANA timezone string, defaulting to Australia/Sydney."""
    tz_key = (timezone_name or "").strip() or DEFAULT_TIMEZONE
    try:
        return ZoneInfo(tz_key)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Invalid timezone: {tz_key}") from exc


def encode_sources(value: Union[List[str], str, None]) -> str:
    """Serialize list[str] sources to JSON text while preserving plain-text strings."""
    if value is None:
        return ""
    if isinstance(value, list):
        cleaned = [str(item).strip() for item in value if str(item).strip()]
        return json.dumps(cleaned, ensure_ascii=False)
    return str(value).strip()


def decode_sources(raw: Optional[str]) -> Union[List[str], str]:
    """Deserialize JSON-encoded list[str] sources or return plain-text string as-is."""
    text = (raw or "").strip()
    if not text:
        return ""
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(item) for item in parsed]
        except ValueError:
            pass
    return text


def job_id_for_task(task_id: int) -> str:
    return f"scheduled_task_{task_id}"


def build_trigger(
    trigger_type: str,
    run_at: str,
    timezone_name: Optional[str] = DEFAULT_TIMEZONE,
):
    """Parse and validate a 'once' ISO datetime or 5-field 'cron' expression into an APScheduler trigger."""
    raw = (run_at or "").strip()
    if not raw:
        raise ValueError("run_at must not be empty")

    tz = resolve_timezone(timezone_name)
    if trigger_type == "once":
        normalized = raw.replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(normalized)
        except ValueError as exc:
            raise ValueError(f"Invalid ISO datetime for once task: {raw}") from exc
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return DateTrigger(run_date=dt)

    if trigger_type == "cron":
        try:
            return CronTrigger.from_crontab(raw, timezone=tz)
        except ValueError as exc:
            raise ValueError(f"Invalid 5-field cron expression: {raw}") from exc

    raise ValueError(f"Unsupported trigger_type: {trigger_type}")


class TaskSchedulerService:
    """Manages scheduled_tasks in APScheduler, restoring pending jobs from SQLite on startup."""

    def __init__(
        self,
        session_factory: Callable[[], Session] = SessionLocal,
        http_client_factory: Optional[Callable[[float], httpx.AsyncClient]] = None,
    ) -> None:
        self._session_factory = session_factory
        self._http_client_factory = http_client_factory or (
            lambda timeout: httpx.AsyncClient(timeout=timeout)
        )
        self._scheduler: Optional[AsyncIOScheduler] = None

    @property
    def is_running(self) -> bool:
        return self._scheduler is not None and self._scheduler.running

    def start(self) -> int:
        """Start AsyncIOScheduler on the active event loop and restore tasks from SQLite."""
        if self._scheduler is None:
            self._scheduler = AsyncIOScheduler(timezone=resolve_timezone(DEFAULT_TIMEZONE))
        if not self._scheduler.running:
            self._scheduler.start()
        restored = self.restore_tasks()
        logger.info("Task scheduler started; restored %d scheduled task(s)", restored)
        return restored

    def shutdown(self) -> None:
        """Stop APScheduler cleanly."""
        if self._scheduler is not None:
            if self._scheduler.running:
                self._scheduler.shutdown(wait=False)
            self._scheduler = None
            logger.info("Task scheduler stopped")

    def register_task(self, task: ScheduledTask) -> bool:
        """Register or replace a task job in APScheduler."""
        if self._scheduler is None:
            return False
        if task.trigger_type == "once" and task.status != "PENDING":
            return False
        trigger = build_trigger(task.trigger_type, task.run_at, task.timezone)
        self._scheduler.add_job(
            self.execute_task,
            trigger=trigger,
            id=job_id_for_task(task.id),
            args=[task.id],
            replace_existing=True,
            misfire_grace_time=300,
        )
        return True

    def cancel_task(self, task_id: int) -> None:
        """Remove a task job from APScheduler if scheduled."""
        if self._scheduler is None:
            return
        try:
            self._scheduler.remove_job(job_id_for_task(task_id))
        except JobLookupError:
            pass

    def get_next_run_time(self, task_id: int) -> Optional[str]:
        """Return ISO-8601 next scheduled run time if the job is currently active."""
        if self._scheduler is None:
            return None
        job = self._scheduler.get_job(job_id_for_task(task_id))
        if job and job.next_run_time:
            return job.next_run_time.isoformat(timespec="seconds")
        return None

    def restore_tasks(self) -> int:
        """Reload all pending once tasks and active cron tasks from SQLite."""
        if self._scheduler is None:
            return 0
        restored = 0
        with self._session_factory() as db:
            rows = (
                db.query(ScheduledTask)
                .filter(
                    or_(
                        ScheduledTask.trigger_type == "cron",
                        ScheduledTask.status == "PENDING",
                    )
                )
                .order_by(ScheduledTask.id.asc())
                .all()
            )
            for task in rows:
                try:
                    if self.register_task(task):
                        restored += 1
                except ValueError as exc:
                    logger.warning("Skipping invalid scheduled task #%s: %s", task.id, exc)
        return restored

    async def _send_bark_fallback(self, content: str, *, downgraded: bool) -> bool:
        """Send content via the existing Bark provider configuration."""
        if not Bark.is_configured():
            logger.warning("Bark fallback skipped: Bark is not configured")
            return False
        title = "定时提醒（微信降级）" if downgraded else "定时提醒"
        body = f"[定时任务兜底] {content}" if downgraded else content
        message = NotifyRequest(
            source="wxbot-scheduler",
            level="warning",
            title=title,
            body=body,
        )
        try:
            async with self._http_client_factory(BARK_FALLBACK_TIMEOUT_SECONDS) as client:
                await Bark(client).send(message)
            return True
        except Exception as exc:
            logger.warning("Bark fallback push failed: %s", exc)
            return False

    async def execute_task(self, task_id: int) -> Optional[str]:
        """Execute a due task: WeChat first (strict 3s timeout), immediate Bark fallback on failure."""
        with self._session_factory() as db:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                return None
            room_id = (task.room_id or "").strip()
            task_type = (task.task_type or "text").strip() or "text"
            content = task.content
            format_spec = task.format_spec or ""
            sources = decode_sources(task.sources)
            fallback_bark = bool(task.fallback_bark)

        new_status = "FAILED"
        if room_id:
            async with self._http_client_factory(WXBOT_TIMEOUT_SECONDS) as client:
                ok, reason = await send_wxbot_message(
                    room_id,
                    content,
                    client,
                    task_type=task_type,
                    format_spec=format_spec,
                    sources=sources,
                )
            if ok:
                new_status = "SENT_WECHAT"
            else:
                logger.info(
                    "Task #%s WeChat send failed (%s); fallback_bark=%s",
                    task_id,
                    reason,
                    fallback_bark,
                )
                if fallback_bark:
                    bark_ok = await self._send_bark_fallback(content, downgraded=True)
                    new_status = "FALLBACK_BARK" if bark_ok else "FAILED"
        elif fallback_bark:
            bark_ok = await self._send_bark_fallback(content, downgraded=False)
            new_status = "FALLBACK_BARK" if bark_ok else "FAILED"

        with self._session_factory() as db:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if task:
                task.status = new_status
                db.commit()

        return new_status


task_scheduler = TaskSchedulerService()
