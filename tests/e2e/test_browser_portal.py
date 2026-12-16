"""Desktop and mobile Playwright E2E tests for Pi Stealth Portal.

Entry point:
    python -m unittest discover -s tests/e2e -v
"""
from __future__ import annotations

import os
import re
import socket
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit

from playwright.sync_api import Browser, BrowserContext, Page, Route, expect, sync_playwright

from tests.e2e.server_harness import (
    IsolatedPortalInfo,
    IsolatedPortalServer,
    SYNTHETIC_CHAPTER_CONTENT,
    SYNTHETIC_CHAPTER_TITLE,
    SYNTHETIC_NOTE_TITLE,
    SYNTHETIC_USERS,
    install_outbound_network_guard,
)


@dataclass(frozen=True)
class ViewportProfile:
    name: str
    width: int
    height: int
    is_mobile: bool
    has_touch: bool
    username: str
    password: str
    activation_code: str


VIEWPORT_PROFILES: Tuple[ViewportProfile, ...] = (
    ViewportProfile(
        name="mobile_393x852",
        width=393,
        height=852,
        is_mobile=True,
        has_touch=True,
        username=SYNTHETIC_USERS[0][0],
        password=SYNTHETIC_USERS[0][1],
        activation_code=SYNTHETIC_USERS[0][2],
    ),
    ViewportProfile(
        name="tablet_820x1180",
        width=820,
        height=1180,
        is_mobile=False,
        has_touch=True,
        username=SYNTHETIC_USERS[1][0],
        password=SYNTHETIC_USERS[1][1],
        activation_code=SYNTHETIC_USERS[1][2],
    ),
    ViewportProfile(
        name="laptop_1512x982",
        width=1512,
        height=982,
        is_mobile=False,
        has_touch=False,
        username=SYNTHETIC_USERS[2][0],
        password=SYNTHETIC_USERS[2][1],
        activation_code=SYNTHETIC_USERS[2][2],
    ),
    ViewportProfile(
        name="desktop_1920x1080",
        width=1920,
        height=1080,
        is_mobile=False,
        has_touch=False,
        username=SYNTHETIC_USERS[3][0],
        password=SYNTHETIC_USERS[3][1],
        activation_code=SYNTHETIC_USERS[3][2],
    ),
)


class PageGuard:
    """Tracks uncaught JS exceptions, blocked outbound requests, and layout overflow."""

    def __init__(self, context: BrowserContext, page: Page, allowed_origin: str) -> None:
        self.context = context
        self.page = page
        self.allowed_origin = allowed_origin.rstrip("/")
        self.page_errors: List[str] = []
        self.blocked_requests: List[str] = []

        self.page.on("pageerror", self._on_pageerror)
        self.context.route("**/*", self._route_filter)

    def _on_pageerror(self, error: Exception) -> None:
        self.page_errors.append(str(error))

    def _route_filter(self, route: Route) -> None:
        url = route.request.url
        parsed = urlsplit(url)
        if parsed.scheme in {"data", "blob", "about"}:
            route.continue_()
            return
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin == self.allowed_origin:
            route.continue_()
            return
        self.blocked_requests.append(url)
        route.abort("blockedbyclient")

    def assert_no_runtime_errors(self, stage: str) -> None:
        if self.page_errors:
            raise AssertionError(
                f"Uncaught JS exception(s) at stage '{stage}': {self.page_errors}"
            )

    def assert_no_external_requests(self, stage: str) -> None:
        if self.blocked_requests:
            raise AssertionError(
                f"Blocked outbound browser request(s) at stage '{stage}': {self.blocked_requests}"
            )

    def assert_no_horizontal_overflow(self, stage: str) -> None:
        metrics = self.page.evaluate(
            """() => ({
                scrollWidth: document.documentElement.scrollWidth,
                clientWidth: document.documentElement.clientWidth,
                innerWidth: window.innerWidth,
            })"""
        )
        scroll_w = int(metrics["scrollWidth"])
        client_w = int(metrics["clientWidth"])
        if scroll_w > client_w + 1:
            raise AssertionError(
                f"Unexpected horizontal overflow at stage '{stage}': "
                f"scrollWidth={scroll_w}px > clientWidth={client_w}px"
            )

    def assert_clean(self, stage: str) -> None:
        self.assert_no_runtime_errors(stage)
        self.assert_no_external_requests(stage)
        self.assert_no_horizontal_overflow(stage)


def _failure_screenshot_path(label: str) -> Path:
    """Allocate a PNG screenshot path strictly inside a temporary directory."""
    env_dir = os.getenv("PORTAL_E2E_FAILURE_DIR", "").strip()
    if env_dir:
        base = Path(env_dir)
        base.mkdir(parents=True, exist_ok=True)
    else:
        base = Path(tempfile.mkdtemp(prefix="portal-e2e-failures-"))
    safe_label = re.sub(r"[^a-zA-Z0-9_.-]+", "_", label)
    return base / f"{safe_label}.png"


def _launch_chromium(playwright) -> Tuple[Browser, bool]:
    """Launch headless Chromium, falling back to single-process under macOS Mach-port sandboxes."""
    try:
        return playwright.chromium.launch(headless=True), False
    except Exception as exc:
        msg = str(exc)
        if "MachPortRendezvousServer" in msg or "bootstrap_check_in" in msg:
            return (
                playwright.chromium.launch(
                    headless=True,
                    args=["--single-process", "--no-zygote", "--disable-gpu"],
                ),
                True,
            )
        raise


class PortalBrowserE2ETests(unittest.TestCase):
    """End-to-end Playwright journeys across mobile, tablet, laptop, and desktop viewports."""

    _server: Optional[IsolatedPortalServer] = None
    _server_info: IsolatedPortalInfo
    _playwright = None
    _browser: Optional[Browser] = None
    _single_process: bool = False

    @classmethod
    def setUpClass(cls) -> None:
        cls._server = None
        cls._playwright = None
        cls._browser = None
        cls._single_process = False
        try:
            cls._server = IsolatedPortalServer()
            cls._server_info = cls._server.start()
            cls._playwright = sync_playwright().start()
            cls._browser, cls._single_process = _launch_chromium(cls._playwright)
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._browser is not None:
            try:
                cls._browser.close()
            except Exception:
                pass
            cls._browser = None
        if cls._playwright is not None:
            cls._playwright.stop()
            cls._playwright = None
        if cls._server is not None:
            cls._server.stop()
            cls._server = None

    def _acquire_browser(self) -> Tuple[Browser, bool]:
        """Return (browser, should_close_after_test). Single-process Chromium needs a fresh instance per test."""
        cls = type(self)
        if cls._browser is not None and cls._browser.is_connected():
            if cls._single_process:
                browser = cls._browser
                cls._browser = None
                return browser, True
            return cls._browser, False
        browser, is_single = _launch_chromium(cls._playwright)
        cls._single_process = is_single
        if is_single:
            return browser, True
        cls._browser = browser
        return browser, False

    def _new_isolated_session(
        self, browser: Browser, profile: ViewportProfile
    ) -> Tuple[BrowserContext, Page, PageGuard]:
        context = browser.new_context(
            viewport={"width": profile.width, "height": profile.height},
            is_mobile=profile.is_mobile,
            has_touch=profile.has_touch,
            locale="zh-CN",
            timezone_id="Australia/Sydney",
        )
        page = context.new_page()
        page.set_default_timeout(10000)
        guard = PageGuard(context, page, self._server_info.base_url)
        return context, page, guard

    def _run_full_journey(self, profile: ViewportProfile) -> None:
        base_url = self._server_info.base_url
        browser, close_browser = self._acquire_browser()
        context, page, guard = self._new_isolated_session(browser, profile)
        try:
            # 1. Anonymous landing page: public apps visible, 18+ app completely hidden
            resp = page.goto(f"{base_url}/", wait_until="domcontentloaded")
            self.assertIsNotNone(resp)
            self.assertEqual(resp.status, 200)

            capsule = page.locator("#identity-capsule")
            expect(capsule).to_be_visible()
            expect(page.locator("#identity-name")).to_have_text("访客")
            expect(page.locator("a.service-card[href='/go/pi-status-note']")).to_be_visible()
            expect(page.locator("a.service-card[href='/go/novel-reader']")).to_have_count(0)
            guard.assert_clean(f"{profile.name}:anonymous_home")

            # Anonymous direct navigation to restricted app must return Stealth 404
            restricted_anon = page.goto(f"{base_url}/apps/novel-reader", wait_until="domcontentloaded")
            self.assertIsNotNone(restricted_anon)
            self.assertEqual(restricted_anon.status, 404)
            expect(page.locator("h1.code")).to_have_text("404")
            guard.assert_clean(f"{profile.name}:anonymous_restricted_404")

            # Return to home page
            page.goto(f"{base_url}/", wait_until="domcontentloaded")
            expect(capsule).to_be_visible()

            # 2. Login with synthetic account
            capsule.click()
            expect(page.locator("#user-dropdown-menu")).to_be_visible()
            page.locator("#menu-item-login").click()
            expect(page.locator("#modal-login")).to_be_visible()
            guard.assert_clean(f"{profile.name}:login_modal")

            page.locator("#input-username").fill(profile.username)
            page.locator("#input-password").fill(profile.password)
            page.locator("#form-login button[type='submit']").click()

            expect(page.locator("#modal-login")).to_be_hidden()
            expect(page.locator("#identity-name")).to_have_text(profile.username)
            # Logged-in standard user still does not see 18+ restricted app before redemption
            expect(page.locator("a.service-card[href='/go/novel-reader']")).to_have_count(0)
            guard.assert_clean(f"{profile.name}:logged_in_home")

            # 3. Redeem synthetic activation code to unlock 18+ restricted app
            capsule.click()
            expect(page.locator("#user-dropdown-menu")).to_be_visible()
            page.locator("#menu-item-activate").click()
            expect(page.locator("#modal-activate")).to_be_visible()
            guard.assert_clean(f"{profile.name}:activate_modal")

            page.locator("#input-activation-code").fill(profile.activation_code)
            page.locator("#form-activate button[type='submit']").click()

            expect(page.locator("#activate-feedback")).to_be_visible()
            expect(page.locator("#activate-feedback")).to_contain_text("激活成功")
            expect(page.locator("#modal-activate")).to_be_hidden()

            restricted_card = page.locator("a.service-card[href='/go/novel-reader']")
            expect(restricted_card).to_be_visible()
            guard.assert_clean(f"{profile.name}:post_activation_home")

            # 4. Open unlocked restricted app & exercise inline HTML script
            restricted_card.click()
            page.wait_for_url(re.compile(r"/apps/novel-reader$"))
            expect(page.locator("#reader-page-title")).to_contain_text("本地小说阅读")
            expect(page.locator("#tier1-epochs button.tier-item")).to_contain_text("epoch1")
            chapter_btn = page.locator("#tier3-chapters button.tier-item").first
            expect(chapter_btn).to_contain_text(SYNTHETIC_CHAPTER_TITLE)
            guard.assert_clean(f"{profile.name}:restricted_app_index")

            chapter_btn.click()
            expect(page.locator("#reader-view")).to_be_visible()
            expect(page.locator("#chapter-title")).to_have_text(SYNTHETIC_CHAPTER_TITLE)
            expect(page.locator("#chapter-body")).to_contain_text(SYNTHETIC_CHAPTER_CONTENT)

            # Operate inline reader font control
            page.locator(".reader-controls button", has_text="A+").click()
            guard.assert_clean(f"{profile.name}:restricted_app_reading")

            # 5. Reload restricted app & verify session persistence + resume inline script
            reload_resp = page.reload(wait_until="domcontentloaded")
            self.assertIsNotNone(reload_resp)
            self.assertEqual(reload_resp.status, 200)
            expect(page.locator("#resume-banner")).to_be_visible()
            page.locator("#btn-resume-read").click()
            expect(page.locator("#chapter-body")).to_contain_text(SYNTHETIC_CHAPTER_CONTENT)
            guard.assert_clean(f"{profile.name}:restricted_app_after_reload")

            # Return home and also exercise public built-in notes app inline script
            page.locator("a.back-link").click()
            page.wait_for_url(re.compile(r"/$"))
            expect(page.locator("#identity-name")).to_have_text(profile.username)
            expect(page.locator("a.service-card[href='/go/novel-reader']")).to_be_visible()

            page.locator("a.service-card[href='/go/pi-status-note']").click()
            page.wait_for_url(re.compile(r"/apps/pi-status-note$"))
            expect(page.locator("#note-grid")).to_contain_text(SYNTHETIC_NOTE_TITLE)
            guard.assert_clean(f"{profile.name}:notes_app")

            page.locator("a.back-link").click()
            page.wait_for_url(re.compile(r"/$"))
            expect(page.locator("#identity-name")).to_have_text(profile.username)

            # 6. Logout and verify UI reset + cookie removal
            capsule.click()
            expect(page.locator("#user-dropdown-menu")).to_be_visible()
            logout_btn = page.locator("#menu-item-logout")
            expect(logout_btn).to_be_visible()
            logout_btn.click()

            expect(page.locator("#identity-name")).to_have_text("访客")
            expect(page.locator("a.service-card[href='/go/novel-reader']")).to_have_count(0)
            remaining_cookies = {c["name"] for c in context.cookies()}
            self.assertNotIn("pi_dash_session", remaining_cookies)
            self.assertNotIn("pi_dash_guest", remaining_cookies)
            guard.assert_clean(f"{profile.name}:post_logout_home")

            # 7. Revisit restricted page after logout -> must be blocked with Stealth 404
            post_logout_resp = page.goto(f"{base_url}/apps/novel-reader", wait_until="domcontentloaded")
            self.assertIsNotNone(post_logout_resp)
            self.assertEqual(post_logout_resp.status, 404)
            expect(page.locator("h1.code")).to_have_text("404")
            expect(page.locator("#chapter-body")).to_have_count(0)
            guard.assert_clean(f"{profile.name}:post_logout_restricted_404")

        except Exception as exc:
            screenshot_path: Optional[Path] = None
            try:
                screenshot_path = _failure_screenshot_path(profile.name)
                page.screenshot(path=str(screenshot_path), full_page=True)
            except Exception:
                screenshot_path = None
            if screenshot_path is not None:
                raise AssertionError(
                    f"{exc}\n[synthetic failure screenshot saved to temp dir: {screenshot_path}]"
                ) from exc
            raise
        finally:
            # Never persist cookies or storage_state; dispose browser context immediately.
            try:
                context.close()
            except Exception:
                pass
            if close_browser:
                try:
                    browser.close()
                except Exception:
                    pass

    def test_viewport_mobile_393x852(self) -> None:
        self._run_full_journey(VIEWPORT_PROFILES[0])

    def test_viewport_tablet_820x1180(self) -> None:
        self._run_full_journey(VIEWPORT_PROFILES[1])

    def test_viewport_laptop_1512x982(self) -> None:
        self._run_full_journey(VIEWPORT_PROFILES[2])

    def test_viewport_desktop_1920x1080(self) -> None:
        self._run_full_journey(VIEWPORT_PROFILES[3])


class BrowserAssertionGuardTests(unittest.TestCase):
    """Negative self-checks proving key E2E assertions actually catch regressions."""

    _playwright = None
    _browser: Optional[Browser] = None
    _single_process: bool = False

    @classmethod
    def setUpClass(cls) -> None:
        cls._playwright = None
        cls._browser = None
        cls._single_process = False
        try:
            cls._playwright = sync_playwright().start()
            cls._browser, cls._single_process = _launch_chromium(cls._playwright)
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._browser is not None:
            try:
                cls._browser.close()
            except Exception:
                pass
            cls._browser = None
        if cls._playwright is not None:
            cls._playwright.stop()
            cls._playwright = None

    def _open_guard_page(self) -> Tuple[Page, PageGuard]:
        cls = type(self)
        close_browser = False
        if cls._browser is not None and cls._browser.is_connected():
            if cls._single_process:
                browser = cls._browser
                cls._browser = None
                close_browser = True
            else:
                browser = cls._browser
        else:
            browser, is_single = _launch_chromium(cls._playwright)
            cls._single_process = is_single
            if is_single:
                close_browser = True
            else:
                cls._browser = browser

        context = browser.new_context(viewport={"width": 393, "height": 852})

        def _cleanup() -> None:
            try:
                context.close()
            except Exception:
                pass
            if close_browser:
                try:
                    browser.close()
                except Exception:
                    pass

        self.addCleanup(_cleanup)
        page = context.new_page()
        guard = PageGuard(context, page, urlunsplit(("http", "127.0.0.1:9999", "", "", "")))
        return page, guard

    def test_overflow_assertion_catches_real_overflow(self) -> None:
        page, guard = self._open_guard_page()
        page.set_content(
            "<!doctype html><html><body style='margin:0'>"
            "<div style='width:600px;height:40px;'>wide</div></body></html>"
        )
        with self.assertRaises(AssertionError) as ctx:
            guard.assert_no_horizontal_overflow("synthetic_overflow")
        self.assertIn("horizontal overflow", str(ctx.exception))

    def test_pageerror_assertion_catches_uncaught_js_exception(self) -> None:
        page, guard = self._open_guard_page()
        page.set_content(
            "<!doctype html><html><body>"
            "<script>throw new Error('synthetic uncaught js boom');</script>"
            "</body></html>"
        )
        with self.assertRaises(AssertionError) as ctx:
            guard.assert_no_runtime_errors("synthetic_pageerror")
        self.assertIn("synthetic uncaught js boom", str(ctx.exception))

    def test_browser_route_guard_blocks_external_requests(self) -> None:
        page, guard = self._open_guard_page()
        external_url = urlunsplit(("https", "external-blocked.invalid", "/leak.js", "", ""))
        page.set_content(
            f"<!doctype html><html><body><script src='{external_url}'></script></body></html>"
        )
        with self.assertRaises(AssertionError) as ctx:
            guard.assert_no_external_requests("synthetic_external_request")
        self.assertIn("external-blocked.invalid", str(ctx.exception))

    def test_server_outbound_guard_blocks_external_socket(self) -> None:
        orig_connect = socket.socket.connect
        orig_connect_ex = socket.socket.connect_ex
        orig_create_connection = socket.create_connection
        try:
            install_outbound_network_guard()
            with self.assertRaises(PermissionError):
                socket.create_connection(("203.0.113.10", 443), timeout=1)
        finally:
            socket.socket.connect = orig_connect  # type: ignore[method-assign]
            socket.socket.connect_ex = orig_connect_ex  # type: ignore[method-assign]
            socket.create_connection = orig_create_connection  # type: ignore[assignment]


if __name__ == "__main__":
    unittest.main()
