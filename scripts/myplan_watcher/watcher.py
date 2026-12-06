"""Scheduled myPlan checks and the shared single-run lifecycle."""
import argparse
import asyncio
import logging
import os
import random
import signal
from datetime import datetime

from playwright.async_api import Error as BrowserError

from capture import AuthExpired, CaptureTimeout, capture
from config import DATA, load
from extractor import FieldError
from notify import NotifyClient
from state import SYDNEY, Busy, State, locked


def now():
    return datetime.now(SYDNEY)


def browser_summary(exc):
    description = str(exc).lower()
    if "executable doesn't exist" in description or "executable doesn't" in description:
        return "找不到 Chromium，请检查浏览器安装和 CHROMIUM_EXECUTABLE_PATH"
    if "xserver" in description or "missing x server" in description:
        return "无法连接图形桌面，请在 VNC 或桌面终端补登"
    if "timeout" in description:
        return "Chromium 启动或操作超时"
    return f"Chromium 打开或关闭持久化会话失败 ({type(exc).__name__})"


async def check(config, directory, client, manual=False):
    path = directory / "state.json"
    with locked(directory):
        state = State.read(path)

        def manual_field_warning(exc):
            logging.warning("%s", exc)
            state.field_warning(str(exc), now())
            state.deliver(path, client, now)

        try:
            try:
                reading = await capture(config, directory, manual, manual_field_warning)
            except CaptureTimeout:
                if manual:
                    raise
                logging.warning("抓包超时，浏览器已关闭，30 秒后重试一次")
                await asyncio.sleep(30)
                reading = await capture(config, directory, manual, manual_field_warning)
        except AuthExpired as exc:
            logging.warning("AUTH_EXPIRED · %s", exc)
            state.expired(str(exc), now())
        except FieldError as exc:
            logging.warning("%s", exc)
            state.failure(str(exc), now(), invalid=True)
        except (BrowserError, OSError, RuntimeError, CaptureTimeout) as exc:
            # Browser startup diagnostics may include process environments or login URLs.
            if isinstance(exc, BrowserError):
                reason = browser_summary(exc)
            else:
                reason = str(exc)
            logging.error("检查失败 · %s", reason)
            state.failure(reason, now())
        else:
            state.success(reading, now(), config)
            logging.info("c_gpa=%s  路径 %s", reading.value, reading.path)
            return 0 if state.deliver(path, client, now) else 1

        state.deliver(path, client, now)
        return 1


async def run(daemon=False, manual=False):
    task = asyncio.current_task()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, task.cancel)
    config = load()
    client = NotifyClient(config)
    if manual:
        logging.info("请在浏览器中完成 SSO 和 MFA，可选择 Stay signed in。等待有效 c_gpa…")
    try:
        while True:
            start = loop.time()
            try:
                code = await check(config, DATA, client, manual)
            except Busy as exc:
                logging.info("%s，本轮跳过", exc)
                code = 75
            if not daemon:
                return code
            try:
                from cadence import get_interval_minutes
                base_seconds = get_interval_minutes() * 60
            except Exception:
                base_seconds = 3600
            jitter = min(300, max(15, base_seconds * 0.08))
            interval = base_seconds + random.choice((-1, 1)) * random.uniform(jitter * 0.6, jitter)
            await asyncio.sleep(max(0, start + interval - loop.time()))
    except asyncio.CancelledError:
        logging.info("已停止")
        return 0


def entry(daemon=False, manual=False):
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        return asyncio.run(run(daemon, manual))
    except (ValueError, OSError, TypeError) as exc:
        logging.error("无法完成运行 · %s", exc)
        return 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="UNSW myPlan c_gpa 监控")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--once", action="store_true", help="单次检查")
    group.add_argument("--daemon", action="store_true", help="立即检查并每小时重复")
    raise SystemExit(entry(daemon=parser.parse_args().daemon))
