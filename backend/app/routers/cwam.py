"""Private CWAM observations, configurable check cadence, and on-demand check under the watcher profile lock."""
from __future__ import annotations

import json
import os
import subprocess
from contextlib import closing
from datetime import date

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..config import BASE_DIR, DATA_DIR
from ..database import get_db
from ..dependencies import ensure_service_access, get_current_identity
from ..services.scheduler import portal_scheduler
from scripts.myplan_watcher.cadence import (
    MAX_INTERVAL_MINUTES,
    MIN_INTERVAL_MINUTES,
    connect,
    get_interval_minutes,
    next_run_at,
    set_interval_minutes,
)


def require_access(identity=Depends(get_current_identity), db: Session = Depends(get_db)):
    ensure_service_access("cwam", identity, db)


router = APIRouter(prefix="/api/v1/cwam", dependencies=[Depends(require_access)])


@router.get("")
def observations(response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        state = json.loads((DATA_DIR / "myplan_watcher/state.json").read_text())
    except FileNotFoundError:
        state = {}
    history = state.get("history", [])
    if not history and state.get("last_success_at"):
        history = [{"at": state["last_success_at"], "value": state["last_c_gpa"]}]
    return {"history": history}


@router.post("/refresh")
def refresh(x_cwam_refresh: str = Header(default="")):
    if x_cwam_refresh != "1":
        raise HTTPException(400, "缺少更新标记")
    folder = BASE_DIR / "scripts/myplan_watcher"
    try:
        run = subprocess.run(
            ["/usr/bin/xvfb-run", "-a", str(folder / ".venv/bin/python"), "watcher.py", "--once"],
            cwd=folder,
            env={**os.environ, "HEADLESS": "false"},
        )
    except OSError:
        raise HTTPException(503, "检查环境不可用")
    if run.returncode == 75:
        raise HTTPException(409, "已有检查正在运行")
    if run.returncode:
        raise HTTPException(502, "本次抓取或推送失败")
    portal_scheduler.reschedule("cwam")
    return {"ok": True}


class CadenceSettings(BaseModel):
    interval_minutes: int = Field(..., ge=MIN_INTERVAL_MINUTES, le=MAX_INTERVAL_MINUTES)


def _next_run_iso() -> str | None:
    dt = next_run_at()
    return dt.isoformat(timespec="seconds") if dt else None


@router.get("/settings")
def read_settings(response: Response):
    response.headers["Cache-Control"] = "no-store"
    with closing(connect()) as db:
        interval = get_interval_minutes(db)
    return {
        "interval_minutes": interval,
        "next_run_at": _next_run_iso(),
        "scheduler": portal_scheduler.get_job_status("cwam"),
    }


@router.put("/settings")
def update_settings(body: CadenceSettings):
    with closing(connect()) as db:
        saved = set_interval_minutes(body.interval_minutes, db)
    portal_scheduler.reschedule("cwam")
    return {
        "ok": True,
        "interval_minutes": saved,
        "next_run_at": _next_run_iso(),
    }


class Window(BaseModel):
    term: str = Field(min_length=1, max_length=64)
    start: date
    end: date
    enabled: bool


@router.get("/windows")
def windows():
    with closing(connect()) as db:
        return [dict(row) for row in db.execute("SELECT * FROM windows ORDER BY start,id")]


@router.post("/windows")
@router.put("/windows/{window_id}")
def save_window(window: Window, window_id: int = None):
    if window.start > window.end or not window.term.strip():
        raise HTTPException(422, "请填写学期，结束日期应晚于或等于开始日期")
    values = (window.term.strip(), window.start.isoformat(), window.end.isoformat(), window.enabled)
    with closing(connect()) as db, db:
        if window_id is None:
            db.execute("INSERT INTO windows(term,start,end,enabled) VALUES(?,?,?,?)", values)
        elif not db.execute("UPDATE windows SET term=?,start=?,end=?,enabled=? WHERE id=?", (*values, window_id)).rowcount:
            raise HTTPException(404, "窗口不存在")
    portal_scheduler.reschedule("cwam")
    return {"ok": True, "next_run_at": _next_run_iso()}
