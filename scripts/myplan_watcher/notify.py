"""Local JSON transport. Never forward credentials on a redirect or via a proxy."""
import json
import logging
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class NotifyClient:
    def __init__(self, config):
        self.config = config
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def send(self, event):
        payload = {"source": "myplan-watcher", **event}
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "X-Notify-Key": self.config.api_key}
        request = Request(self.config.notify_url, headers=headers,
                          data=json.dumps(payload, ensure_ascii=False).encode())
        # Each channel can make two 5-second delivery attempts inside the hub.
        with self.opener.open(request, timeout=30) as response:
            result = json.load(response)
        status = result.get("status") if isinstance(result, dict) else None
        if status not in ("sent", "partial", "suppressed"):
            raise ValueError("推送中枢未确认投递")
        if status == "partial":
            logging.warning("部分通道投递失败，可查看通知中枢日志 ID %s", result.get("log_id"))
