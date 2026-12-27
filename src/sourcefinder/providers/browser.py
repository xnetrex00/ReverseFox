"""One real browser on the user's computer, controlled by the app.

It opens public pages one after another at a fixed, slow pace, never signs in and does not
hide that it is automated. If a site shows a CAPTCHA or a block page, or answers with HTTP
403, 429 or 503, the app stops asking: the window comes to the front and ``Blocked`` is raised.
The user may answer the question there. Nothing here tries to get around a block.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..config import AppConfig, data_dir
from ..interfaces import Blocked, NotConfigured, ProviderUnavailable

if TYPE_CHECKING:
    from playwright.async_api import BrowserContext, Page, Playwright

log = logging.getLogger(__name__)

LOAD_TIMEOUT = 45.0
READY_TIMEOUT = 12.0
#: Edge is part of Windows. Chrome is used where Edge is missing.
CHANNELS = ("msedge", "chrome")

EBAY, AMAZON, GOOGLE = "eBay", "Amazon", "Google"

_BLOCK_STATUS = frozenset({403, 429, 503})
_BLOCK_URL = re.compile(r"/sorry/|captcha|splashui|/errors/validate", re.IGNORECASE)
_BLOCK_TEXT = re.compile(
    r"captcha|ungewöhnlichen datenverkehr|unusual traffic|pardon our interruption"
    r"|geben sie die (?:unten )?angezeigten zeichen|enter the characters you see"
    r"|kein roboter|not a robot|weiter shoppen|continue shopping|zugriff verweigert|access denied"
    r"|checking your browser|browser wird überprüft|sicherheitsüberprüfung|security measure",
    re.IGNORECASE,
)
#: Block pages say little else. Longer pages may contain these words by chance.
_BLOCK_TEXT_LENGTH = 2500
_REFUSE_COOKIES = re.compile(r"^(alle ablehnen|reject all)$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class LoadedPage:
    url: str
    status: int
    html: str


def looks_blocked(status: int, url: str, text: str) -> bool:
    if status in _BLOCK_STATUS or _BLOCK_URL.search(url):
        return True
    return len(text) < _BLOCK_TEXT_LENGTH and bool(_BLOCK_TEXT.search(text))


class Browser:
    """Started on first use. Each site has its own tab, its own pace and one load at a time."""

    def __init__(
        self,
        delays: dict[str, float],
        *,
        profile: Path | None = None,
        executable: str | None = None,
        headless: bool = False,
    ) -> None:
        self._delays = delays
        self._profile = profile
        self._executable = executable  # tests run a bundled Chromium
        self._headless = headless
        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self._tabs: dict[str, Page] = {}
        self._turns: dict[str, asyncio.Lock] = {}
        self._next: dict[str, float] = {}
        #: What the user was told at each block page of a site.
        self._blocks: dict[str, list[str]] = {}
        self._starting = asyncio.Lock()
        self.loads: dict[str, int] = {}
        #: Told about every page: the site, the page, whether it is a block page. For the self-test.
        self.observer: Callable[[str, LoadedPage, bool], None] | None = None

    async def load(self, site: str, url: str, ready: str) -> LoadedPage:
        """Open ``url`` and return the page once ``ready`` (a CSS selector) is there.

        A page without that element is returned as well: the caller knows what it means.
        """
        blocks = self._blocks.setdefault(site, [])
        before = len(blocks)
        async with self._turns.setdefault(site, asyncio.Lock()):
            if len(blocks) > before:
                # Blocked while this call was waiting. Loading now would replace the question
                # that the user should answer.
                raise Blocked(site, blocks[-1])
            pause = self._next.get(site, 0.0) - time.monotonic()
            if pause > 0:
                await asyncio.sleep(pause)
            try:
                return await self._load(site, url, ready)
            finally:
                self._next[site] = time.monotonic() + self._delays.get(site, 5.0)

    async def _load(self, site: str, url: str, ready: str) -> LoadedPage:
        from playwright.async_api import Error, TimeoutError

        tab = await self._tab(site)
        self.loads[site] = self.loads.get(site, 0) + 1
        try:
            response = await tab.goto(
                url, wait_until="domcontentloaded", timeout=LOAD_TIMEOUT * 1000
            )
            status = response.status if response else 200
            await self._check(site, tab, status)
            with contextlib.suppress(TimeoutError):
                await self._wait(tab, ready, may_ask=site == GOOGLE)
            # The question may also come after the page has started to load.
            await self._check(site, tab, status)
            page = LoadedPage(tab.url, status, await tab.content())
            self._tell(site, page, blocked=False)
            return page
        except TimeoutError as exc:
            raise ProviderUnavailable(f"{site} did not answer in time") from exc
        except Error as exc:
            log.info("%s: page load failed: %s", site, exc.message.splitlines()[0])
            if tab.is_closed():
                await self._stop()
                raise ProviderUnavailable("The browser window was closed") from exc
            raise ProviderUnavailable(f"{site} cannot be reached") from exc

    async def _check(self, site: str, tab: Page, status: int) -> None:
        text = await tab.evaluate("() => document.body ? document.body.innerText : ''")
        if not looks_blocked(status, tab.url, text):
            return
        log.warning("%s shows a block page (HTTP %s)", site, status)
        self._tell(site, LoadedPage(tab.url, status, await tab.content()), blocked=True)
        await self._show(tab)
        message = (
            f"{site} is asking for a check or has paused access. Answer it in the browser "
            "window if there is a question, then press Resume. The app also tries again later."
        )
        self._blocks.setdefault(site, []).append(message)
        raise Blocked(site, message)

    def _tell(self, site: str, page: LoadedPage, blocked: bool) -> None:
        if self.observer is not None:
            self.observer(site, page, blocked)

    @staticmethod
    async def _wait(tab: Page, ready: str, may_ask: bool) -> None:
        """Wait for the page's content. Google may ask about cookies first: the answer is no."""
        content = tab.locator(ready).first
        timeout = READY_TIMEOUT * 1000
        if may_ask:
            refuse = tab.get_by_role("button", name=_REFUSE_COOKIES).first
            await content.or_(refuse).first.wait_for(state="attached", timeout=timeout)
            if await refuse.is_visible():
                await refuse.click(timeout=timeout)
        await content.wait_for(state="attached", timeout=timeout)

    async def _show(self, tab: Page) -> None:
        """Bring the window to the front, also when it is minimized."""
        with contextlib.suppress(Exception):
            session = await tab.context.new_cdp_session(tab)
            window = await session.send("Browser.getWindowForTarget")
            await session.send(
                "Browser.setWindowBounds",
                {"windowId": window["windowId"], "bounds": {"windowState": "normal"}},
            )
            await session.detach()
            await tab.bring_to_front()

    async def _tab(self, site: str) -> Page:
        async with self._starting:
            if self._context is None:
                await self._start()
            assert self._context is not None
            tab = self._tabs.get(site)
            if tab is None or tab.is_closed():
                # The browser opens with one empty tab.
                used = set(self._tabs.values())
                free = [p for p in self._context.pages if p not in used and p.url == "about:blank"]
                tab = free[0] if free else await self._context.new_page()
                self._tabs[site] = tab
            return tab

    async def _start(self) -> None:
        from playwright.async_api import Error, async_playwright

        profile = self._profile or data_dir() / "browser"
        profile.mkdir(parents=True, exist_ok=True)
        self._playwright = await async_playwright().start()
        options: dict[str, Any] = {"headless": self._headless, "no_viewport": True}
        if not self._headless:
            options["args"] = ["--start-minimized"]
        attempts: list[dict[str, Any]] = (
            [{"executable_path": self._executable}]
            if self._executable
            else [{"channel": channel} for channel in CHANNELS]
        )
        problem = ""
        for attempt in attempts:
            try:
                context = await self._playwright.chromium.launch_persistent_context(
                    str(profile), **options, **attempt
                )
            except Error as exc:
                problem = exc.message.splitlines()[0]
                log.info("Browser %s did not start: %s", attempt, problem)
                continue
            context.on("close", lambda _: self._forget())
            self._context = context
            return
        await self._stop()
        raise NotConfigured(
            "No browser could be started. SourceFinder needs Microsoft Edge or Google Chrome, "
            f"and only one SourceFinder may run at a time. ({problem})"
        )

    def _forget(self) -> None:
        self._context = None
        self._tabs.clear()

    async def _stop(self) -> None:
        context, playwright = self._context, self._playwright
        self._forget()
        self._playwright = None
        with contextlib.suppress(Exception):
            if context is not None:
                await context.close()
        with contextlib.suppress(Exception):
            if playwright is not None:
                await playwright.stop()

    async def version(self) -> str:
        """Start the browser and say which one it is."""
        await self._tab("check")
        assert self._context is not None
        browser = self._context.browser
        return browser.version if browser else "unknown version"

    async def close(self) -> None:
        async with self._starting:
            await self._stop()


# The listing source and the searches of a scan share one window.
_shared: Browser | None = None
_users = 0


def acquire(config: AppConfig) -> Browser:
    global _shared, _users
    if _shared is None:
        pace = config.browser
        _shared = Browser(
            {EBAY: pace.ebay_delay, AMAZON: pace.amazon_delay, GOOGLE: pace.google_delay}
        )
    _users += 1
    return _shared


async def release(browser: Browser) -> None:
    global _shared, _users
    if browser is not _shared:
        await browser.close()
        return
    _users -= 1
    if _users <= 0:
        _shared, _users = None, 0
        await browser.close()


def in_use() -> bool:
    """Whether a scan or a self-test has the browser."""
    return _users > 0


def check() -> str:
    """Start and close the browser. Returns its version, or raises ``NotConfigured``."""

    async def run() -> str:
        browser = Browser({})
        try:
            return await browser.version()
        finally:
            await browser.close()

    if sys.platform == "win32":
        # Playwright starts a helper process, which only this kind of loop can do on Windows.
        loop = asyncio.ProactorEventLoop()
        try:
            return loop.run_until_complete(run())
        finally:
            loop.close()
    return asyncio.run(run())
