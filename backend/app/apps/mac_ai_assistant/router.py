"""Mac Local LLM (Ollama) API router and page renderer."""
from __future__ import annotations

import ipaddress
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...config import DATA_DIR, MAC_AI_ALLOWED_HOSTS
from ...database import get_db
from ...dependencies import (
    CurrentIdentity,
    ensure_service_access,
    get_current_identity,
    require_admin_or_404,
)
from ...models import Service

router = APIRouter(prefix="/api/mac-ai", tags=["mac-ai-assistant"])

APP_DATA_DIR = DATA_DIR / "mac_ai_assistant"
CONFIG_FILE = APP_DATA_DIR / "config.json"
DEFAULT_CONFIG = {
    "ollama_url": os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"),
    "default_model": "qwen2.5:14b",
    "system_prompt": "你是一个运行在本地 Mac 节点上的离线 AI 助手，请简洁、准确地回答问题。",
}
TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")


def _require_access(identity: CurrentIdentity, db: Session) -> None:
    ensure_service_access("mac-ai-assistant", identity, db)


def _validate_ollama_url(raw_url: str) -> str:
    cleaned = raw_url.strip().rstrip("/")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise HTTPException(status_code=400, detail="仅支持 http 或 https 节点地址")
    if parsed.username or parsed.password:
        raise HTTPException(status_code=400, detail="节点地址不允许包含认证凭据")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise HTTPException(status_code=400, detail="节点地址缺少有效主机名")

    if MAC_AI_ALLOWED_HOSTS:
        if host not in MAC_AI_ALLOWED_HOSTS:
            raise HTTPException(status_code=400, detail=f"节点主机 {host} 不在允许白名单内")
        return cleaned

    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        return cleaned

    try:
        ip = ipaddress.ip_address(host)
        if ip.is_unspecified or ip.is_link_local or ip.is_multicast:
            raise HTTPException(status_code=400, detail="不允许使用该网络地址")
        if ip.is_loopback or ip.is_private or (ip.version == 4 and ip in TAILSCALE_NET):
            return cleaned
    except ValueError:
        pass

    raise HTTPException(
        status_code=400,
        detail="仅允许本机、局域网私有 IP、Tailscale 节点或 .local 地址（可通过 MAC_AI_ALLOWED_HOSTS 显式放行）",
    )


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
    merged["ollama_url"] = _validate_ollama_url(merged["ollama_url"] or DEFAULT_CONFIG["ollama_url"])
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
        return {
            "online": True,
            "is_admin": identity.is_admin,
            "config": cfg,
            "models": models,
            "error": None,
        }
    except Exception as exc:
        return {
            "online": False,
            "is_admin": identity.is_admin,
            "config": cfg,
            "models": [],
            "error": str(exc),
        }


@router.put("/config")
def update_ollama_config(
    body: OllamaConfigRequest,
    identity: CurrentIdentity = Depends(require_admin_or_404),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    cur = _load_config()
    cur["ollama_url"] = _validate_ollama_url(body.ollama_url)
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
    ollama_url = _validate_ollama_url(cfg["ollama_url"])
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
    url = f"{ollama_url}/api/chat"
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
