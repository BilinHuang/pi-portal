"""Private CWAM observations and an on-demand check under the watcher profile lock."""
import json
import os
import subprocess

from fastapi import APIRouter, Depends, Header, HTTPException, Response

from ..config import DATA_DIR, BASE_DIR
from contextlib import closing
from datetime import date
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from ..database import get_db
from ..models import Service
from ..dependencies import get_current_identity, can_launch_service
from scripts.myplan_watcher.cadence import connect


def require_access(identity=Depends(get_current_identity), db: Session = Depends(get_db)):
    service = db.query(Service).filter_by(slug="cwam").first()
    if not service or not can_launch_service(identity, service):
        raise HTTPException(404, "Not Found")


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
        run = subprocess.run(["/usr/bin/xvfb-run", "-a", str(folder / ".venv/bin/python"),
                              "watcher.py", "--once"], cwd=folder, env={**os.environ, "HEADLESS": "false"})
    except OSError:
        raise HTTPException(503, "检查环境不可用")
    if run.returncode == 75:
        raise HTTPException(409, "已有检查正在运行")
    if run.returncode:
        raise HTTPException(502, "本次抓取或推送失败")
    return {"ok": True}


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
    return {"ok": True}
