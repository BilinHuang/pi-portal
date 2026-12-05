"""Coordinate concurrent delivery, keyed cooldowns and durable history."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import timezone
import fcntl
import hashlib
import json

import httpx
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from ... import config
from ...models import NotificationLog, utc_now
from ...schemas import ChannelResult, NotifyRequest, NotifyResponse
from .providers import BaseNotifyProvider, PROVIDERS, ProviderError

ATTEMPT_TIMEOUT = 5.0


@asynccontextmanager
async def serialize_key(key):
    if key is None:
        yield
        return

    # Bounded lock files shared by workers on the same Mac/Pi. A process exit
    # releases flock. Never hold a SQLite transaction while awaiting a provider.
    directory = config.DATA_DIR / ".notify-locks"
    directory.mkdir(exist_ok=True)
    bucket = hashlib.sha256(key.encode()).hexdigest()[:2]
    with (directory / bucket).open("a") as stream:
        while True:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(0.05)
        yield


def in_cooldown(db: Session, message: NotifyRequest) -> bool:
    latest = (
        db.query(NotificationLog.created_at)
        .filter(NotificationLog.dedup_key == message.dedup_key,
                NotificationLog.status.in_(("sent", "partial")))
        .order_by(NotificationLog.created_at.desc(), NotificationLog.id.desc())
        .first()
    )
    db.rollback()  # release the read connection before network I/O
    if latest is None:
        return False
    age = utc_now() - latest.created_at.replace(tzinfo=timezone.utc)
    return age.total_seconds() < message.cooldown_sec


async def deliver(provider: BaseNotifyProvider, message: NotifyRequest) -> ChannelResult:
    for attempt in (1, 2):
        try:
            await asyncio.wait_for(
                provider.send(message.title, message.body, message.level, message.source),
                timeout=ATTEMPT_TIMEOUT,
            )
            return ChannelResult(status="sent", attempts=attempt)
        except (asyncio.TimeoutError, httpx.TimeoutException):
            reason = "timeout"
        except httpx.HTTPStatusError as exc:
            reason = f"http_{exc.response.status_code}"
        except httpx.RequestError:
            reason = "network_error"
        except ProviderError as exc:
            reason = str(exc)
        except Exception:
            # Isolate unexpected adapter failures. Raw exceptions can contain
            # credentials in request URLs or echoed upstream responses.
            reason = "provider_error"
    return ChannelResult(status="failed", attempts=2, reason=reason)


async def dispatch(message, channels, client):
    results = {}
    active = {}
    for name in channels:
        provider = PROVIDERS.get(name)
        if provider is None:
            results[name] = ChannelResult(status="failed", reason="unknown_channel")
        elif not provider.is_configured():
            results[name] = ChannelResult(status="skipped", reason="not_configured")
        else:
            active[name] = provider(client)
    if not active:
        return "failed", results, "no_configured_channels"

    deliveries = await asyncio.gather(*(deliver(provider, message) for provider in active.values()))
    results.update(zip(active, deliveries))
    if not any(result.status == "sent" for result in deliveries):
        return "failed", results, "all_deliveries_failed"
    incomplete = any(result.status == "failed" for result in results.values())
    explicitly_skipped = message.channels and any(r.status == "skipped" for r in results.values())
    return ("partial" if incomplete or explicitly_skipped else "sent"), results, None


def persist(db, message, channels, status, results):
    row = NotificationLog(
        source=message.source, title=message.title, body=message.body, level=message.level,
        dedup_key=message.dedup_key, channels_requested=json.dumps(channels, ensure_ascii=False),
        delivery_results=json.dumps({name: result.model_dump() for name, result in results.items()}),
        status=status,
    )
    db.add(row)
    db.flush()
    log_id = row.id
    db.commit()
    return log_id


async def notify(db: Session, message: NotifyRequest, client: httpx.AsyncClient) -> NotifyResponse:
    channels = list(dict.fromkeys(message.channels or config.NOTIFY_ROUTES[message.level]))
    async with serialize_key(message.dedup_key):
        if message.dedup_key and message.cooldown_sec and await run_in_threadpool(in_cooldown, db, message):
            status, error = "suppressed", None
            results = {name: ChannelResult(status="suppressed", reason="cooldown") for name in channels}
        else:
            status, results, error = await dispatch(message, channels, client)
        log_id = await run_in_threadpool(persist, db, message, channels, status, results)
    return NotifyResponse(log_id=log_id, status=status, delivery_results=results, error=error)
