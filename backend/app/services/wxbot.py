"""Windows WeChat Bot (wxbot) HTTP proxy client and shared Bearer/Admin auth guard."""
from __future__ import annotations

import asyncio
import hmac
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote

import httpx
from fastapi import Depends, HTTPException, Request

from .. import config
from ..dependencies import CurrentIdentity, get_current_identity
from .notify.providers import http_endpoint

WXBOT_TIMEOUT_SECONDS = 3.0


def valid_bot_token(request: Request) -> bool:
    """Validate BOT_API_TOKEN via Authorization: Bearer or X-Bot-Token header."""
    expected = config.BOT_API_TOKEN.encode()
    if not expected:
        return False
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    candidates = [request.headers.get("x-bot-token", "").strip()]
    if scheme.lower() == "bearer" and token.strip():
        candidates.append(token.strip())
    return any(hmac.compare_digest(key.encode(), expected) for key in candidates if key)


def require_bot_or_admin(
    request: Request,
    identity: CurrentIdentity = Depends(get_current_identity),
) -> None:
    """Allow either an authenticated portal admin or a valid BOT_API_TOKEN caller."""
    if identity.is_admin or valid_bot_token(request):
        return
    raise HTTPException(status_code=401, detail="Unauthorized")


def is_wxbot_configured() -> bool:
    """Return True if WIN_BOT_URL is a valid HTTP(S) base URL."""
    return bool(config.WIN_BOT_URL and http_endpoint(config.WIN_BOT_URL))


def _bot_headers() -> Dict[str, str]:
    headers: Dict[str, str] = {"Accept": "application/json"}
    if config.BOT_API_TOKEN:
        headers["Authorization"] = f"Bearer {config.BOT_API_TOKEN}"
    return headers


async def fetch_wxbot_status(client: httpx.AsyncClient) -> Dict[str, Any]:
    """Query {WIN_BOT_URL}/status with a strict 3-second timeout."""
    if not is_wxbot_configured():
        return {"online": False}
    url = f"{config.WIN_BOT_URL.rstrip('/')}/status"
    try:
        response = await asyncio.wait_for(
            client.get(url, headers=_bot_headers(), timeout=WXBOT_TIMEOUT_SECONDS),
            timeout=WXBOT_TIMEOUT_SECONDS,
        )
        if response.status_code != 200:
            return {"online": False}
        data = response.json()
        if not isinstance(data, dict):
            return {"online": False}
        result: Dict[str, Any] = {
            "online": True,
            "enabled": bool(data.get("enabled", False)),
            "game_mode": bool(data.get("game_mode", False)),
        }
        for key, value in data.items():
            if key not in result:
                result[key] = value
        return result
    except (asyncio.TimeoutError, httpx.HTTPError, ValueError):
        return {"online": False}


async def toggle_wxbot(enabled: bool, client: httpx.AsyncClient) -> Tuple[bool, Dict[str, Any]]:
    """Forward pause/resume toggle to {WIN_BOT_URL}/control with a 3-second timeout."""
    if not is_wxbot_configured():
        return False, {"online": False, "detail": "WIN_BOT_URL is not configured"}
    url = f"{config.WIN_BOT_URL.rstrip('/')}/control"
    try:
        response = await asyncio.wait_for(
            client.post(
                url,
                headers=_bot_headers(),
                json={"enabled": enabled},
                timeout=WXBOT_TIMEOUT_SECONDS,
            ),
            timeout=WXBOT_TIMEOUT_SECONDS,
        )
        if response.status_code != 200:
            return False, {
                "online": False,
                "detail": f"WxBot returned HTTP {response.status_code}",
            }
        try:
            data = response.json()
            if not isinstance(data, dict):
                data = {}
        except ValueError:
            data = {}
        result: Dict[str, Any] = {
            "online": True,
            "enabled": bool(data.get("enabled", enabled)),
        }
        if "game_mode" in data:
            result["game_mode"] = bool(data["game_mode"])
        for key, value in data.items():
            if key not in result:
                result[key] = value
        return True, result
    except (asyncio.TimeoutError, httpx.TimeoutException):
        return False, {"online": False, "detail": "WxBot request timed out"}
    except httpx.HTTPError:
        return False, {"online": False, "detail": "Unable to connect to WxBot"}


async def send_wxbot_message(
    room_id: str,
    content: str,
    client: httpx.AsyncClient,
    *,
    task_type: str = "text",
    format_spec: str = "",
    sources: Any = "",
) -> Tuple[bool, str]:
    """Push a scheduled message or AI prompt job to {WIN_BOT_URL}/send with a strict 3-second timeout."""
    if not is_wxbot_configured():
        return False, "wxbot_not_configured"
    url = f"{config.WIN_BOT_URL.rstrip('/')}/send"
    payload = {
        "room_id": room_id,
        "task_type": task_type or "text",
        "content": content,
        "format_spec": format_spec or "",
        "sources": sources if isinstance(sources, list) else (sources or ""),
    }
    try:
        response = await asyncio.wait_for(
            client.post(
                url,
                headers=_bot_headers(),
                json=payload,
                timeout=WXBOT_TIMEOUT_SECONDS,
            ),
            timeout=WXBOT_TIMEOUT_SECONDS,
        )
        if response.status_code in (200, 202):
            return True, "sent_wechat"
        return False, f"http_{response.status_code}"
    except (asyncio.TimeoutError, httpx.TimeoutException):
        return False, "timeout"
    except httpx.HTTPError:
        return False, "connection_error"


async def fetch_wxbot_chats(client: httpx.AsyncClient) -> Tuple[bool, Dict[str, Any]]:
    """Query {WIN_BOT_URL}/chats with a strict 3-second timeout."""
    if not is_wxbot_configured():
        return False, {"online": False, "detail": "WIN_BOT_URL is not configured"}
    url = f"{config.WIN_BOT_URL.rstrip('/')}/chats"
    try:
        response = await asyncio.wait_for(
            client.get(url, headers=_bot_headers(), timeout=WXBOT_TIMEOUT_SECONDS),
            timeout=WXBOT_TIMEOUT_SECONDS,
        )
        if response.status_code != 200:
            return False, {"online": False, "detail": f"WxBot returned HTTP {response.status_code}"}
        data = response.json()
        if not isinstance(data, dict):
            return False, {"online": False, "detail": "Invalid response from WxBot"}
        return True, data
    except (asyncio.TimeoutError, httpx.TimeoutException):
        return False, {"online": False, "detail": "WxBot request timed out"}
    except (httpx.HTTPError, ValueError):
        return False, {"online": False, "detail": "Unable to connect to WxBot"}


async def fetch_wxbot_chat_configs(client: httpx.AsyncClient) -> Tuple[bool, Dict[str, Any]]:
    """Query {WIN_BOT_URL}/chat-configs with a strict 3-second timeout."""
    if not is_wxbot_configured():
        return False, {"online": False, "detail": "WIN_BOT_URL is not configured"}
    url = f"{config.WIN_BOT_URL.rstrip('/')}/chat-configs"
    try:
        response = await asyncio.wait_for(
            client.get(url, headers=_bot_headers(), timeout=WXBOT_TIMEOUT_SECONDS),
            timeout=WXBOT_TIMEOUT_SECONDS,
        )
        if response.status_code != 200:
            return False, {"online": False, "detail": f"WxBot returned HTTP {response.status_code}"}
        data = response.json()
        if not isinstance(data, dict):
            return False, {"online": False, "detail": "Invalid response from WxBot"}
        return True, data
    except (asyncio.TimeoutError, httpx.TimeoutException):
        return False, {"online": False, "detail": "WxBot request timed out"}
    except (httpx.HTTPError, ValueError):
        return False, {"online": False, "detail": "Unable to connect to WxBot"}


async def push_wxbot_chat_configs(
    payload: Dict[str, Any],
    client: httpx.AsyncClient,
) -> Tuple[bool, Dict[str, Any]]:
    """Push chat config update/reset/replace/pull to {WIN_BOT_URL}/chat-configs (3s timeout)."""
    if not is_wxbot_configured():
        return False, {"online": False, "detail": "WIN_BOT_URL is not configured"}
    url = f"{config.WIN_BOT_URL.rstrip('/')}/chat-configs"
    try:
        response = await asyncio.wait_for(
            client.post(
                url,
                headers=_bot_headers(),
                json=payload,
                timeout=WXBOT_TIMEOUT_SECONDS,
            ),
            timeout=WXBOT_TIMEOUT_SECONDS,
        )
        try:
            data = response.json()
            if not isinstance(data, dict):
                data = {}
        except ValueError:
            data = {}
        if response.status_code != 200:
            return False, {
                "online": True,
                "status_code": response.status_code,
                "detail": data.get("error") or data.get("detail") or f"WxBot returned HTTP {response.status_code}",
            }
        return True, data
    except (asyncio.TimeoutError, httpx.TimeoutException):
        return False, {"online": False, "detail": "WxBot request timed out"}
    except httpx.HTTPError:
        return False, {"online": False, "detail": "Unable to connect to WxBot"}


async def fetch_wxbot_memories(
    client: httpx.AsyncClient,
    *,
    room_id: Optional[str] = None,
    include_pending: bool = False,
) -> Tuple[bool, Dict[str, Any]]:
    """Query {WIN_BOT_URL}/memories or /memories/<room_id> with a strict 3-second timeout."""
    if not is_wxbot_configured():
        return False, {"online": False, "status_code": 503, "detail": "WIN_BOT_URL is not configured"}
    base = config.WIN_BOT_URL.rstrip("/")
    params: Dict[str, str] = {}
    if room_id:
        url = f"{base}/memories/{quote(room_id, safe='@')}"
        if include_pending:
            params["include_pending"] = "1"
    else:
        url = f"{base}/memories"
    try:
        response = await asyncio.wait_for(
            client.get(
                url,
                headers=_bot_headers(),
                params=params or None,
                timeout=WXBOT_TIMEOUT_SECONDS,
            ),
            timeout=WXBOT_TIMEOUT_SECONDS,
        )
        try:
            data = response.json()
            if not isinstance(data, dict):
                data = {}
        except ValueError:
            data = {}
        if response.status_code != 200:
            return False, {
                "online": True,
                "status_code": response.status_code,
                "detail": data.get("error") or data.get("detail") or f"WxBot returned HTTP {response.status_code}",
            }
        return True, data
    except (asyncio.TimeoutError, httpx.TimeoutException):
        return False, {"online": False, "status_code": 503, "detail": "WxBot request timed out"}
    except httpx.HTTPError:
        return False, {"online": False, "status_code": 503, "detail": "Unable to connect to WxBot"}


async def update_wxbot_memory(
    room_id: str,
    payload: Dict[str, Any],
    client: httpx.AsyncClient,
) -> Tuple[bool, Dict[str, Any]]:
    """Forward real-time memory edit/clear action to {WIN_BOT_URL}/memories/<room_id>."""
    if not is_wxbot_configured():
        return False, {"online": False, "status_code": 503, "detail": "WIN_BOT_URL is not configured"}
    url = f"{config.WIN_BOT_URL.rstrip('/')}/memories/{quote(room_id, safe='@')}"
    try:
        response = await asyncio.wait_for(
            client.post(
                url,
                headers=_bot_headers(),
                json=payload,
                timeout=WXBOT_TIMEOUT_SECONDS,
            ),
            timeout=WXBOT_TIMEOUT_SECONDS,
        )
        try:
            data = response.json()
            if not isinstance(data, dict):
                data = {}
        except ValueError:
            data = {}
        if response.status_code != 200:
            return False, {
                "online": True,
                "status_code": response.status_code,
                "detail": data.get("error") or data.get("detail") or f"WxBot returned HTTP {response.status_code}",
            }
        return True, data
    except (asyncio.TimeoutError, httpx.TimeoutException):
        return False, {"online": False, "status_code": 503, "detail": "WxBot request timed out"}
    except httpx.HTTPError:
        return False, {"online": False, "status_code": 503, "detail": "Unable to connect to WxBot"}


async def fetch_wxbot_style_cards(
    client: httpx.AsyncClient,
    *,
    card_id: Optional[str] = None,
    include_json: bool = False,
) -> Tuple[bool, Dict[str, Any]]:
    """Query {WIN_BOT_URL}/style-cards or /style-cards/<card_id> with a strict 3-second timeout."""
    if not is_wxbot_configured():
        return False, {"online": False, "status_code": 503, "detail": "WIN_BOT_URL is not configured"}
    base = config.WIN_BOT_URL.rstrip("/")
    params: Dict[str, str] = {}
    if card_id:
        url = f"{base}/style-cards/{quote(card_id, safe='')}"
    else:
        url = f"{base}/style-cards"
        if include_json:
            params["include_json"] = "1"
    try:
        response = await asyncio.wait_for(
            client.get(
                url,
                headers=_bot_headers(),
                params=params or None,
                timeout=WXBOT_TIMEOUT_SECONDS,
            ),
            timeout=WXBOT_TIMEOUT_SECONDS,
        )
        try:
            data = response.json()
            if not isinstance(data, dict):
                data = {}
        except ValueError:
            data = {}
        if response.status_code != 200:
            return False, {
                "online": True,
                "status_code": response.status_code,
                "detail": data.get("error") or data.get("detail") or f"WxBot returned HTTP {response.status_code}",
            }
        return True, data
    except (asyncio.TimeoutError, httpx.TimeoutException):
        return False, {"online": False, "status_code": 503, "detail": "WxBot request timed out"}
    except httpx.HTTPError:
        return False, {"online": False, "status_code": 503, "detail": "Unable to connect to WxBot"}


async def mutate_wxbot_style_card(
    payload: Dict[str, Any],
    client: httpx.AsyncClient,
    *,
    card_id: Optional[str] = None,
) -> Tuple[bool, Dict[str, Any]]:
    """Forward upsert/delete style card action to {WIN_BOT_URL}/style-cards[/<card_id>]."""
    if not is_wxbot_configured():
        return False, {"online": False, "status_code": 503, "detail": "WIN_BOT_URL is not configured"}
    base = config.WIN_BOT_URL.rstrip("/")
    url = f"{base}/style-cards/{quote(card_id, safe='')}" if card_id else f"{base}/style-cards"
    try:
        response = await asyncio.wait_for(
            client.post(
                url,
                headers=_bot_headers(),
                json=payload,
                timeout=WXBOT_TIMEOUT_SECONDS,
            ),
            timeout=WXBOT_TIMEOUT_SECONDS,
        )
        try:
            data = response.json()
            if not isinstance(data, dict):
                data = {}
        except ValueError:
            data = {}
        if response.status_code != 200:
            return False, {
                "online": True,
                "status_code": response.status_code,
                "detail": data.get("error") or data.get("detail") or f"WxBot returned HTTP {response.status_code}",
            }
        return True, data
    except (asyncio.TimeoutError, httpx.TimeoutException):
        return False, {"online": False, "status_code": 503, "detail": "WxBot request timed out"}
    except httpx.HTTPError:
        return False, {"online": False, "status_code": 503, "detail": "Unable to connect to WxBot"}
