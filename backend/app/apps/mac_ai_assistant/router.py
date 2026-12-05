"""Mac Local LLM (Ollama) API router and page renderer."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...config import DATA_DIR
from ...database import get_db
from ...dependencies import CurrentIdentity, can_launch_service, get_current_identity
from ...models import Service

router = APIRouter(prefix="/api/mac-ai", tags=["mac-ai-assistant"])

APP_DATA_DIR = DATA_DIR / "mac_ai_assistant"
CONFIG_FILE = APP_DATA_DIR / "config.json"
DEFAULT_CONFIG = {
    "ollama_url": os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"),
    "default_model": "qwen2.5:14b",
    "system_prompt": "你是一个运行在本地 Mac 节点上的离线 AI 助手，请简洁、准确地回答问题。",
}


def _require_access(identity: CurrentIdentity, db: Session) -> None:
    svc = db.query(Service).filter(Service.slug == "mac-ai-assistant").first()
    if svc and not can_launch_service(identity, svc):
        raise HTTPException(status_code=404, detail="Not Found")


def _load_config() -> Dict[str, str]:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            return {**DEFAULT_CONFIG, **{k: str(v) for k, v in data.items() if k in DEFAULT_CONFIG}}
        except Exception:
            pass
    return dict(DEFAULT_CONFIG)


def _save_config(cfg: Dict[str, str]) -> Dict[str, str]:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    merged = {**DEFAULT_CONFIG, **cfg}
    merged["ollama_url"] = merged["ollama_url"].strip().rstrip("/") or DEFAULT_CONFIG["ollama_url"]
    CONFIG_FILE.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    return merged


class OllamaConfigRequest(BaseModel):
    ollama_url: str = Field(..., min_length=4)
    default_model: Optional[str] = None
    system_prompt: Optional[str] = None


class ChatMessage(BaseModel):
    role: str
    content: str


class OllamaChatRequest(BaseModel):
    model: str
    messages: List[ChatMessage]
    system_prompt: Optional[str] = ""
    temperature: float = 0.7


@router.get("/status")
def get_ollama_status(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    cfg = _load_config()
    url = f"{cfg['ollama_url'].rstrip('/')}/api/tags"
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=3) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
        models = [
            {
                "name": m.get("name", ""),
                "size_gb": round((m.get("size") or 0) / (1024 ** 3), 2),
                "modified_at": m.get("modified_at", ""),
            }
            for m in payload.get("models", [])
            if m.get("name")
        ]
        return {"online": True, "config": cfg, "models": models, "error": None}
    except Exception as exc:
        return {"online": False, "config": cfg, "models": [], "error": str(exc)}


@router.put("/config")
def update_ollama_config(
    body: OllamaConfigRequest,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    cur = _load_config()
    cur["ollama_url"] = body.ollama_url.strip().rstrip("/")
    if body.default_model is not None:
        cur["default_model"] = body.default_model.strip()
    if body.system_prompt is not None:
        cur["system_prompt"] = body.system_prompt
    return {"config": _save_config(cur)}


@router.post("/chat")
def chat_with_ollama(
    body: OllamaChatRequest,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    cfg = _load_config()
    msgs: List[Dict[str, str]] = []
    if body.system_prompt and body.system_prompt.strip():
        msgs.append({"role": "system", "content": body.system_prompt.strip()})
    for m in body.messages:
        if m.content.strip():
            msgs.append({"role": "assistant" if m.role == "assistant" else "user", "content": m.content})
    if not msgs:
        raise HTTPException(status_code=400, detail="消息不能为空")

    req_payload = {
        "model": body.model.strip() or cfg["default_model"],
        "messages": msgs,
        "stream": False,
        "options": {"temperature": max(0.0, min(2.0, body.temperature))},
    }
    url = f"{cfg['ollama_url'].rstrip('/')}/api/chat"
    req = urllib.request.Request(
        url,
        data=json.dumps(req_payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        content = (data.get("message") or {}).get("content", "")
        return {
            "reply": content,
            "model": data.get("model", req_payload["model"]),
            "eval_count": data.get("eval_count"),
        }
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="ignore")[:240]
        raise HTTPException(status_code=502, detail=f"Ollama HTTP {e.code}: {detail}")
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"无法连接 Mac Ollama 节点: {exc}")


def render_page(service: Service, identity: CurrentIdentity) -> str:
    html = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    return html.replace("__SERVICE_NAME__", service.name)
