"""Durable watcher state and pending notifications, guarded by one profile lock."""
import fcntl
import json
import logging
import os
import tempfile
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from zoneinfo import ZoneInfo

from extractor import normalized

SYDNEY = ZoneInfo("Australia/Sydney")


class Busy(Exception):
    pass


@contextmanager
def locked(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "watcher.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Busy("另一个检查或人工登录正在使用 Profile") from exc
        yield


@dataclass
class State:
    last_c_gpa: str | int | float | None = None
    last_json_path: str | None = None
    last_checked_at: str | None = None
    last_success_at: str | None = None
    auth_status: str = "ok"
    consecutive_failures: int = 0
    last_heartbeat_date: str | None = None
    pending: list = field(default_factory=list)
    cooldowns: dict = field(default_factory=dict)

    @classmethod
    def read(cls, path):
        try:
            with path.open(encoding="utf-8") as handle:
                return cls(**json.load(handle))
        except FileNotFoundError:
            return cls()

    def save(self, path):
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8",
                                         delete=False) as handle:
            temp = Path(handle.name)
            try:
                json.dump(asdict(self), handle, ensure_ascii=False, indent=2, allow_nan=False)
                handle.flush()
                os.fsync(handle.fileno())
            except BaseException:
                temp.unlink(missing_ok=True)
                raise
        try:
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)

    def queue(self, level, title, body, now, key=None, cooldown=None, heartbeat=None):
        event = {"level": level, "title": title, "body": body}
        if key:
            event["dedup_key"] = key
        if cooldown:
            if now.timestamp() < self.cooldowns.get(key, 0):
                return
            if any(item["event"].get("dedup_key") == key for item in self.pending):
                return
            event["cooldown_sec"] = cooldown
        self.pending.append({"event": event, "heartbeat": heartbeat})

    def success(self, reading, now):
        stamp = now.isoformat(timespec="seconds")
        value = reading.value
        old = self.last_c_gpa
        if self.auth_status == "expired":
            self.queue("info", "myPlan 登录已恢复", f"{stamp} 已重新读到 c_gpa={value}", now)
        if old is None:
            self.queue("info", "myPlan c_gpa 基准已建立",
                       f"{reading.path} = {value}，悉尼检测时间 {stamp}", now)
        elif normalized(old) != normalized(value):
            change = f"{old} -> {value}"
            self.queue("critical", f"myPlan c_gpa {change}（{stamp}）",
                       f"{reading.path}，{change}，悉尼检测时间 {stamp}", now,
                       key=f"myplan-cgpa-{value}")
        self.auth_status = "ok"
        self.consecutive_failures = 0
        self.last_checked_at = self.last_success_at = stamp
        self.last_c_gpa = value
        self.last_json_path = reading.path
        today = now.date().isoformat()
        if (now.hour >= 9 and self.last_heartbeat_date != today
                and not any(item["heartbeat"] == today for item in self.pending)):
            self.queue("info", "myPlan 每日心跳", f"c_gpa={value}，最近检测时间 {stamp}",
                       now, heartbeat=today)

    def expired(self, reason, now):
        self.last_checked_at = now.isoformat(timespec="seconds")
        self.auth_status = "expired"
        self.consecutive_failures = 0
        self.queue("critical", "myPlan 登录失效 · AUTH_EXPIRED",
                   f"{reason}。请在树莓派 VNC 桌面运行 manual_login.py 完成 SSO + MFA。",
                   now, key="myplan-auth-expired", cooldown=21600)

    def failure(self, reason, now, invalid=False):
        self.last_checked_at = now.isoformat(timespec="seconds")
        self.consecutive_failures += 1
        if invalid:
            self.queue("warning", "myPlan c_gpa 字段异常", reason, now)
        if self.consecutive_failures >= 3:
            self.queue("warning", "myPlan 连续运行异常",
                       f"连续失败 {self.consecutive_failures} 次。{reason}",
                       now, key="myplan-runtime-error", cooldown=14400)

    def deliver(self, path, client, clock=lambda: datetime.now(SYDNEY)):
        # Commit the observation and its events together before any network I/O.
        self.save(path)
        for item in self.pending.copy():
            event = item["event"]
            try:
                client.send(event)
            except HTTPError as exc:
                logging.error("推送返回 HTTP %d，保留事件 %s", exc.code, event["title"])
                if exc.code in (400, 422, 502, 503):
                    # Another level may use different, healthy notification channels.
                    continue
                break
            except (OSError, HTTPException, ValueError) as exc:
                logging.error("推送失败 (%s)，%d 条待发送，将在下次检查重试",
                              getattr(exc, "code", type(exc).__name__), len(self.pending))
                break
            if item["heartbeat"]:
                self.last_heartbeat_date = max(self.last_heartbeat_date or "", item["heartbeat"])
            if "cooldown_sec" in event:
                self.cooldowns[event["dedup_key"]] = clock().timestamp() + event["cooldown_sec"]
            self.pending.remove(item)
            self.save(path)
        return not self.pending
