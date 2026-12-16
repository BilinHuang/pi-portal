"""Scheduled task center REST endpoints (/api/tasks) with BOT_API_TOKEN or Admin auth."""
from __future__ import annotations

from datetime import timezone
from typing import List, Literal, Optional, Union

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import case
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import ScheduledTask
from ..services.task_scheduler import (
    DEFAULT_TIMEZONE,
    TaskSchedulerService,
    build_trigger,
    decode_sources,
    encode_sources,
    task_scheduler,
)
from ..services.wxbot import require_bot_or_admin

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


class TaskCreateRequest(BaseModel):
    trigger_type: Literal["once", "cron"]
    run_at: str = Field(..., min_length=1, max_length=64)
    timezone: Optional[str] = Field(default=DEFAULT_TIMEZONE, max_length=64)
    room_id: Optional[str] = Field(default="", max_length=128)
    room_name: Optional[str] = Field(default="", max_length=200)
    task_type: Literal["text", "ai_prompt"] = "text"
    content: str = Field(..., min_length=1, max_length=4000)
    format_spec: Optional[str] = Field(default="", max_length=2000)
    sources: Optional[Union[List[str], str]] = None
    fallback_bark: bool = True


class TaskUpdateRequest(BaseModel):
    trigger_type: Optional[Literal["once", "cron"]] = None
    run_at: Optional[str] = Field(default=None, min_length=1, max_length=64)
    timezone: Optional[str] = Field(default=None, max_length=64)
    room_id: Optional[str] = Field(default=None, max_length=128)
    room_name: Optional[str] = Field(default=None, max_length=200)
    task_type: Optional[Literal["text", "ai_prompt"]] = None
    content: Optional[str] = Field(default=None, min_length=1, max_length=4000)
    format_spec: Optional[str] = Field(default=None, max_length=2000)
    sources: Optional[Union[List[str], str]] = None
    fallback_bark: Optional[bool] = None


def get_task_scheduler() -> TaskSchedulerService:
    return task_scheduler


def _serialize_task(task: ScheduledTask, scheduler: TaskSchedulerService) -> dict:
    created = task.created_at
    if created is not None and created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return {
        "id": task.id,
        "trigger_type": task.trigger_type,
        "run_at": task.run_at,
        "timezone": task.timezone or DEFAULT_TIMEZONE,
        "room_id": task.room_id or "",
        "room_name": task.room_name or "",
        "task_type": task.task_type or "text",
        "content": task.content,
        "format_spec": task.format_spec or "",
        "sources": decode_sources(task.sources),
        "fallback_bark": bool(task.fallback_bark),
        "status": task.status,
        "created_at": created.isoformat() if created else None,
        "next_run_time": scheduler.get_next_run_time(task.id),
    }


@router.post("", status_code=201, dependencies=[Depends(require_bot_or_admin)])
def create_task(
    payload: TaskCreateRequest,
    db: Session = Depends(get_db),
    scheduler: TaskSchedulerService = Depends(get_task_scheduler),
):
    """Create a one-shot ('once') or recurring ('cron') task and register it in APScheduler."""
    tz_name = (payload.timezone or "").strip() or DEFAULT_TIMEZONE
    try:
        build_trigger(payload.trigger_type, payload.run_at, tz_name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    content = payload.content.strip()
    if not content:
        raise HTTPException(status_code=422, detail="content must not be empty")

    task = ScheduledTask(
        trigger_type=payload.trigger_type,
        run_at=payload.run_at.strip(),
        timezone=tz_name,
        room_id=(payload.room_id or "").strip(),
        room_name=(payload.room_name or "").strip(),
        task_type=payload.task_type,
        content=content,
        format_spec=(payload.format_spec or "").strip(),
        sources=encode_sources(payload.sources),
        fallback_bark=payload.fallback_bark,
        status="PENDING",
    )

    db.add(task)
    db.commit()
    db.refresh(task)

    scheduler.register_task(task)
    return _serialize_task(task, scheduler)


@router.get("", dependencies=[Depends(require_bot_or_admin)])
def list_tasks(
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    scheduler: TaskSchedulerService = Depends(get_task_scheduler),
):
    """List pending/recurring tasks first, followed by recently executed tasks."""
    priority = case(
        (ScheduledTask.status == "PENDING", 0),
        (ScheduledTask.trigger_type == "cron", 1),
        else_=2,
    )
    rows = (
        db.query(ScheduledTask)
        .order_by(priority.asc(), ScheduledTask.created_at.desc(), ScheduledTask.id.desc())
        .limit(limit)
        .all()
    )
    items = [_serialize_task(row, scheduler) for row in rows]
    return {"items": items, "total": len(items)}


@router.put("/{task_id}", dependencies=[Depends(require_bot_or_admin)])
@router.patch("/{task_id}", dependencies=[Depends(require_bot_or_admin)])
def update_task(
    task_id: int,
    payload: TaskUpdateRequest,
    db: Session = Depends(get_db),
    scheduler: TaskSchedulerService = Depends(get_task_scheduler),
):
    """Update an existing scheduled task and sync its APScheduler job."""
    task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    new_trigger_type = payload.trigger_type if payload.trigger_type is not None else task.trigger_type
    new_run_at = payload.run_at.strip() if payload.run_at is not None else task.run_at
    new_timezone = (
        (payload.timezone.strip() or DEFAULT_TIMEZONE)
        if payload.timezone is not None
        else (task.timezone or DEFAULT_TIMEZONE)
    )

    try:
        build_trigger(new_trigger_type, new_run_at, new_timezone)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if payload.content is not None:
        cleaned_content = payload.content.strip()
        if not cleaned_content:
            raise HTTPException(status_code=422, detail="content must not be empty")
        task.content = cleaned_content

    schedule_changed = (
        (new_trigger_type != task.trigger_type)
        or (new_run_at != task.run_at)
        or (new_timezone != (task.timezone or DEFAULT_TIMEZONE))
    )
    task.trigger_type = new_trigger_type
    task.run_at = new_run_at
    task.timezone = new_timezone

    if payload.room_id is not None:
        task.room_id = payload.room_id.strip()
    if payload.room_name is not None:
        task.room_name = payload.room_name.strip()
    if payload.task_type is not None:
        task.task_type = payload.task_type
    if payload.format_spec is not None:
        task.format_spec = payload.format_spec.strip()
    if payload.sources is not None:
        task.sources = encode_sources(payload.sources)
    if payload.fallback_bark is not None:
        task.fallback_bark = payload.fallback_bark

    if schedule_changed and (task.trigger_type == "once" or task.status != "PENDING"):
        task.status = "PENDING"

    db.commit()
    db.refresh(task)

    scheduler.cancel_task(task.id)
    scheduler.register_task(task)
    return _serialize_task(task, scheduler)


@router.delete("/{task_id}", dependencies=[Depends(require_bot_or_admin)])
def delete_task(
    task_id: int,
    db: Session = Depends(get_db),
    scheduler: TaskSchedulerService = Depends(get_task_scheduler),
):
    """Cancel a scheduled task in APScheduler and remove it from SQLite."""
    task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    scheduler.cancel_task(task_id)
    db.delete(task)
    db.commit()
    return {"ok": True, "deleted_id": task_id}
