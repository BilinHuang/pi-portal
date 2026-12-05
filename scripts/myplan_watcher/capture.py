"""One Chromium lifetime per attempt. Observe only the audit page's XHR/fetch."""
import asyncio
import json
import logging
import re
from urllib.parse import urlsplit

from playwright.async_api import Error as BrowserError
from playwright.async_api import TimeoutError as BrowserTimeout
from playwright.async_api import async_playwright

from extractor import FieldError, extract

TIMEOUT = 45


class AuthExpired(Exception):
    pass


class CaptureTimeout(Exception):
    pass


def sso_host(url):
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if host in {"login.microsoftonline.com", "sso.unsw.edu.au", "adfs"}:
        return host
    if host.endswith(".unsw.edu.au") and host.split(".")[0] in {"adfs", "sso"}:
        return host
    return None


def audit_response(response):
    return (response.request.resource_type in {"xhr", "fetch"}
            and "getauditinfo" in urlsplit(response.url).path.lower())


async def observe(page, url, manual, on_invalid):
    queue = asyncio.Queue()
    last_issue = "未收到匹配响应"

    def received(response):
        if audit_response(response):
            queue.put_nowait(response)

    def closed(*_):
        queue.put_nowait(None)

    page.on("response", received)
    page.on("close", closed)
    page.on("crash", closed)

    async def navigate_and_read():
        nonlocal last_issue
        try:
            navigation = await page.goto(url, wait_until="commit", timeout=TIMEOUT * 1000)
            if navigation and navigation.status in (401, 403):
                reason = f"审计页面 HTTP {navigation.status}，请在 VNC 中确认能打开审计页"
                if not manual:
                    raise AuthExpired(reason)
                logging.warning("%s，等待人工登录或刷新", reason)
        except BrowserTimeout:
            if not manual:
                raise
            logging.warning("首次导航超时，可在浏览器中刷新审计页继续登录")
        while True:
            response = await queue.get()
            if response is None:
                raise RuntimeError("浏览器页面已关闭或崩溃")
            if response.status in {401, 403} and not manual:
                raise AuthExpired(f"getauditinfo HTTP {response.status}")
            if response.status != 200:
                last_issue = f"getauditinfo HTTP {response.status}"
                continue
            try:
                text = await response.text()
                # myPlan can prepend an anti-XSSI marker before the JSON document.
                text = re.sub(r"^\s*\)\s*\]\s*\}'[,]\s*", "", text, count=1)
                document = json.loads(text)
            except (ValueError, UnicodeError, BrowserError) as exc:
                last_issue = f"getauditinfo HTTP 200 无法读取 JSON ({type(exc).__name__})"
                logging.warning("%s", last_issue)
                continue
            if not manual and (host := sso_host(page.url)):
                raise AuthExpired(f"审计页已转至 {host}")
            try:
                return extract(document)
            except FieldError as exc:
                if not manual:
                    raise
                on_invalid(exc)

    try:
        return await asyncio.wait_for(navigate_and_read(), None if manual else TIMEOUT)
    except (asyncio.TimeoutError, BrowserTimeout) as exc:
        if not manual and (host := sso_host(page.url)):
            raise AuthExpired(f"审计页最终停留在 {host}") from exc
        raise CaptureTimeout(f"等待审计页或响应超过 {TIMEOUT} 秒，{last_issue}") from exc
    except BrowserError as exc:
        if not manual and (host := sso_host(page.url)):
            raise AuthExpired(f"审计页最终停留在 {host}") from exc
        # Navigation errors may contain SSO redirect URLs. Keep only Chromium's error code.
        code = re.search(r"net::ERR_[A-Z_]+", str(exc))
        if code and code[0] in {"net::ERR_TIMED_OUT", "net::ERR_CONNECTION_TIMED_OUT"}:
            raise CaptureTimeout(code[0]) from exc
        raise RuntimeError(code[0] if code else "浏览器导航失败") from exc
    finally:
        page.remove_listener("response", received)
        page.remove_listener("close", closed)
        page.remove_listener("crash", closed)


async def capture(config, directory, manual=False, on_invalid=None):
    async with async_playwright() as driver:
        context = await driver.chromium.launch_persistent_context(
            user_data_dir=directory / "profile",
            executable_path=config.executable,
            channel=None if config.executable else "chromium",
            headless=False if manual else config.headless,
            timeout=TIMEOUT * 1000,
            handle_sigint=False,
            handle_sigterm=False,
        )
        try:
            page = context.pages[0] if context.pages else await context.new_page()
            return await observe(page, config.url, manual, on_invalid)
        finally:
            await context.close()
