"""Private CWAM observations and an on-demand check under the watcher profile lock."""
import json
import os
import subprocess

from fastapi import APIRouter, Depends, Header, HTTPException, Response

from ..config import DATA_DIR, BASE_DIR
from ..dependencies import require_admin_or_404

router = APIRouter(prefix="/api/v1/cwam", dependencies=[Depends(require_admin_or_404)])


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
