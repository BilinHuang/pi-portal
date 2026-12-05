"""HTTP adapters. A successful send means the upstream accepted the message."""
from __future__ import annotations

from abc import ABC, abstractmethod

import httpx

from ... import config
from ...schemas import NotifyRequest


class ProviderError(Exception):
    """A diagnostic safe to include in the delivery log."""


def http_endpoint(value: str) -> bool:
    try:
        url = httpx.URL(value)
        return url.scheme in ("http", "https") and bool(url.host)
    except httpx.InvalidURL:
        return False


def accepted(response: httpx.Response, field: str, success: int) -> dict:
    response.raise_for_status()
    payload = response.json()
    code = payload.get(field) if isinstance(payload, dict) else None
    if type(code) is not int:
        raise ProviderError("invalid_response")
    if code != success:
        raise ProviderError(f"provider_code_{code}")
    return payload


class BaseNotifyProvider(ABC):
    name: str

    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    @classmethod
    @abstractmethod
    def is_configured(cls) -> bool:
        """Return whether this adapter has its required settings."""

    @abstractmethod
    async def send(self, message: NotifyRequest) -> None:
        """Deliver once, raising on transport or application-level rejection."""


class WxPusher(BaseNotifyProvider):
    name = "wxpusher"

    @classmethod
    def is_configured(cls):
        return bool(config.WXPUSHER_APP_TOKEN and config.WXPUSHER_UID)

    async def send(self, message: NotifyRequest):
        response = await self.client.post(
            "https://wxpusher.zjiecode.com/api/send/message",
            json={
                "appToken": config.WXPUSHER_APP_TOKEN,
                "uids": [config.WXPUSHER_UID],
                "summary": message.title[:100],
                "content": f"{message.title}\n\n{message.body}",
                "contentType": 1,
            },
        )
        tasks = accepted(response, "code", 1000).get("data")
        if not isinstance(tasks, list) or len(tasks) != 1 or not isinstance(tasks[0], dict):
            raise ProviderError("invalid_response")
        if tasks[0].get("code") != 1000:
            raise ProviderError("recipient_rejected")


class WeCom(BaseNotifyProvider):
    name = "wecom"

    @classmethod
    def is_configured(cls):
        return all((
            http_endpoint(config.WECOM_API_BASE_URL),
            config.WECOM_CORP_ID, config.WECOM_CORP_SECRET,
            config.WECOM_AGENT_ID.isascii() and config.WECOM_AGENT_ID.isdecimal(),
            config.WECOM_TO_USER,
        ))

    async def send(self, message: NotifyRequest):
        base = config.WECOM_API_BASE_URL
        response = await self.client.get(
            f"{base}/cgi-bin/gettoken",
            params={"corpid": config.WECOM_CORP_ID, "corpsecret": config.WECOM_CORP_SECRET},
        )
        token = accepted(response, "errcode", 0).get("access_token")
        if not isinstance(token, str) or not token:
            raise ProviderError("missing_access_token")
        response = await self.client.post(
            f"{base}/cgi-bin/message/send", params={"access_token": token},
            json={
                "msgtype": "text", "agentid": int(config.WECOM_AGENT_ID),
                "touser": config.WECOM_TO_USER, "text": {"content": f"{message.title}\n\n{message.body}"},
            },
        )
        result = accepted(response, "errcode", 0)
        if result.get("invaliduser") or result.get("unlicenseduser"):
            raise ProviderError("recipient_rejected")


class Bark(BaseNotifyProvider):
    name = "bark"

    @classmethod
    def is_configured(cls):
        return bool(config.BARK_DEVICE_KEY and http_endpoint(config.BARK_BASE_URL))

    async def send(self, message: NotifyRequest):
        default_levels = {"info": "passive", "warning": "active", "critical": "timeSensitive"}
        suffix = "info" if message.level == "info" else "alert"
        payload = {
            "device_key": config.BARK_DEVICE_KEY,
            "title": message.title,
            "body": message.body,
            "level": message.bark_level or default_levels[message.level],
            "group": message.bark_group or f"{message.source}-{suffix}",
        }
        for key, value in (("id", message.bark_id), ("sound", message.bark_sound or config.BARK_SOUND),
                           ("url", message.bark_url)):
            if value:
                payload[key] = value
        if message.bark_is_archive is not None:
            payload["isArchive"] = int(message.bark_is_archive)
        if message.bark_call:
            payload["call"] = 1
        response = await self.client.post(f"{config.BARK_BASE_URL}/push", json=payload)
        accepted(response, "code", 200)


class WindowsRelay(BaseNotifyProvider):
    name = "win_wx_relay"

    @classmethod
    def is_configured(cls):
        return bool(config.WIN_WX_RELAY_TOKEN and http_endpoint(config.WIN_WX_RELAY_URL))

    async def send(self, message: NotifyRequest):
        response = await self.client.post(
            config.WIN_WX_RELAY_URL,
            headers={"Authorization": f"Bearer {config.WIN_WX_RELAY_TOKEN}"},
            json=message.model_dump(include={"title", "body", "level", "source"}),
        )
        response.raise_for_status()


PROVIDERS = {provider.name: provider for provider in (WxPusher, WeCom, Bark, WindowsRelay)}
