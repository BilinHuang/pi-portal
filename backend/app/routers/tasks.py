"""Scheduled task center REST endpoints (/api/tasks) with BOT_API_TOKEN or Admin auth."""
from __future__ import annotations

from datetime import timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import case
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import ScheduledTask
from ..services.task_scheduler import TaskSchedulerService, build_trigger, task_scheduler
from ..services.wxbot import require_bot_or_admin

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


class TaskCreateRequest(BaseModel):
    trigger_type: Literal["once", "cron"]
    run_at: str = Field(..., min_length=1, max_length=64)
    room_id: Optional[str] = Field(default="", max_length=128)
    content: str = Field(..., min_length=1, max_length=4000)
    fallback_bark: bool = True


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
        "room_id": task.room_id or "",
        "content": task.content,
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
    try:
        build_trigger(payload.trigger_type, payload.run_at)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    task = ScheduledTask(
        trigger_type=payload.trigger_type,
        run_at=payload.run_at.strip(),
        room_id=(payload.room_id or "").strip(),
        content=payload.content.strip(),
        fallback_bark=payload.fallback_bark,
        status="PENDING",
    )
    if not task.content:
        raise HTTPException(status_code=422, detail="content must not be empty")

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
