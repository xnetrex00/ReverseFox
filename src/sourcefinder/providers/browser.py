"""One real browser on the user's computer, controlled by the app.

It opens public pages with a pause between them, never signs in and does not hide that it is
automated. If a site shows a CAPTCHA or a block page, or answers with HTTP 403, 429 or 503, the
app stops asking that site: the window comes to the front and ``Blocked`` is raised. The user may
answer the question there, and the app notices when that is done. Nothing here tries to get
around a block.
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
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..config import AppConfig, data_dir
from ..interfaces import Blocked, NotConfigured, ProviderUnavailable
from .pace import Pace, PaceFile

if TYPE_CHECKING:
    from playwright.async_api import BrowserContext, Page, Playwright, Response

log = logging.getLogger(__name__)

LOAD_TIMEOUT = 45.0
#: Some check pages let a browser through by themselves after a few seconds.
_PASSES_BY_ITSELF = 8.0
#: Lists that arrive in steps: complete when nothing is added for a moment.
GROW_PAUSE, GROW_TIMEOUT = 0.7, 5.0
#: Edge is part of Windows. Chrome is used where Edge is missing.
CHANNELS = ("msedge", "chrome")

EBAY, AMAZON, GOOGLE = "eBay", "Amazon", "Google"
#: Tabs per site. Pages start one after another, but a slow one does not hold up the next.
LANES = {EBAY: 2, AMAZON: 3, GOOGLE: 2}
#: Seconds from one page to the next at the beginning. The pace then adapts to the site.
FIRST_PAUSE = {EBAY: 2.0, AMAZON: 2.5, GOOGLE: 8.0}
#: How long the content may take to appear. Only Google builds its page after loading it.
_READY_TIMEOUT = {EBAY: 4.0, AMAZON: 4.0, GOOGLE: 12.0}

_VISIBLE_TEXT = "() => document.body ? document.body.innerText : ''"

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


@dataclass(eq=False, slots=True)
class _Question:
    """A block page that stays open for the user."""

    tab: Page
    #: HTTP status of the page that came after it. None while nothing has happened.
    status: int | None = None

    def note(self, response: Response) -> None:
        with contextlib.suppress(Exception):
            if response.request.is_navigation_request() and response.frame == self.tab.main_frame:
                self.status = response.status


class _Site:
    def __init__(self, name: str, pace: Pace) -> None:
        self.name = name
        self.pace = pace
        self.lanes = asyncio.Semaphore(LANES.get(name, 1))
        self.turn = asyncio.Lock()
        self.next_start = 0.0
        self.idle: list[Page] = []
        self.question: _Question | None = None
        #: What the user was told at each block page.
        self.blocks: list[str] = []


class Browser:
    """Started on first use. Each site has its own tabs and its own pace."""

    def __init__(
        self,
        delays: dict[str, float],
        *,
        profile: Path | None = None,
        executable: str | None = None,
        headless: bool = False,
        first_delays: dict[str, float] | None = None,
        paces: PaceFile | None = None,
    ) -> None:
        """``delays`` are the shortest pauses per site, ``first_delays`` those at the beginning.

        ``paces`` remembers between two starts of the app what a site did not tolerate.
        """
        self._delays = delays
        self._first_delays = first_delays or {}
        self._paces = paces
        self._profile = profile
        self._executable = executable  # tests run a bundled Chromium
        self._headless = headless
        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._sites: dict[str, _Site] = {}
        self._known_tabs: set[Page] = set()
        self._starting = asyncio.Lock()
        self._showing: asyncio.Task[None] | None = None
        self.loads: dict[str, int] = {}
        #: Told about every page: the site, the page, whether it is a block page. For the self-test.
        self.observer: Callable[[str, LoadedPage, bool], None] | None = None

    def _site(self, name: str) -> _Site:
        if (site := self._sites.get(name)) is None:
            shortest = self._delays.get(name, 5.0)
            pace = Pace(shortest, self._first_delays.get(name, shortest))
            if self._paces is not None:
                self._paces.restore(name, pace)
            site = self._sites[name] = _Site(name, pace)
        return site

    async def load(self, site: str, url: str, ready: str, *, grows: bool = False) -> LoadedPage:
        """Open ``url`` and return the page once ``ready`` (a CSS selector) is there.

        ``grows``: the page adds more such elements bit by bit, so wait until that is over.
        A page without that element is returned as well: the caller knows what it means.
        """
        at = self._site(site)
        before = len(at.blocks)

        def stop_if_blocked() -> None:
            if len(at.blocks) > before:
                # Blocked while this call was waiting. It must not ask the site again, nor
                # replace the question that the user should answer.
                raise self._blocked(at, at.blocks[-1])

        async with at.lanes:
            async with at.turn:
                stop_if_blocked()
                await asyncio.sleep(max(0.0, at.next_start - time.monotonic()))
                stop_if_blocked()
                async with self._starting:
                    if self._context is None:
                        await self._start()
                at.next_start = time.monotonic() + at.pace.seconds
            return await self._load(at, url, ready, grows)

    async def _load(self, site: _Site, url: str, ready: str, grows: bool) -> LoadedPage:
        from playwright.async_api import Error, TimeoutError

        name = site.name
        tab: Page | None = None
        try:
            tab = await self._tab(site)
            self.loads[name] = self.loads.get(name, 0) + 1
            response = await tab.goto(
                url, wait_until="domcontentloaded", timeout=LOAD_TIMEOUT * 1000
            )
            status = response.status if response else 200
            if await self._is_block(tab, status):
                status = await self._pass_or_raise(site, tab, status, ready)
            with contextlib.suppress(TimeoutError):
                await self._wait(tab, ready, name)
                if grows:
                    await self._wait_for_all(tab, ready)
            # The question may also come after the page has started to load.
            if await self._is_block(tab, status):
                status = await self._pass_or_raise(site, tab, status, ready)
            page = LoadedPage(tab.url, status, await tab.content())
            site.pace.went_well()
            self._tell(name, page, blocked=False)
            return page
        except TimeoutError as exc:
            raise ProviderUnavailable(f"{name} did not answer in time") from exc
        except Error as exc:
            log.info("%s: page load failed: %s", name, exc.message.splitlines()[0])
            if tab is None or tab.is_closed():
                await self._window_closed(tab)
                raise ProviderUnavailable("The browser window was closed") from exc
            raise ProviderUnavailable(f"{name} cannot be reached") from exc
        finally:
            if tab is not None and (site.question is None or site.question.tab is not tab):
                site.idle.append(tab)

    @staticmethod
    async def _is_block(tab: Page, status: int) -> bool:
        return looks_blocked(status, tab.url, await tab.evaluate(_VISIBLE_TEXT))

    async def _pass_or_raise(self, site: _Site, tab: Page, status: int, ready: str) -> int:
        """Give a check that needs no answer the time to finish. Otherwise stop asking the site."""
        from playwright.async_api import TimeoutError

        async with site.turn:  # no further page starts until this is clear
            if site.question is None:
                with contextlib.suppress(TimeoutError):
                    await tab.locator(ready).first.wait_for(
                        state="attached", timeout=_PASSES_BY_ITSELF * 1000
                    )
                    if not await self._is_block(tab, 200):
                        return 200
            await self._stop_asking(site, tab, status)
        raise self._blocked(site, site.blocks[-1])

    async def _stop_asking(self, site: _Site, tab: Page, status: int) -> None:
        log.warning("%s shows a block page (HTTP %s)", site.name, status)
        self._tell(site.name, LoadedPage(tab.url, status, await tab.content()), blocked=True)
        if site.question is not None:
            return  # another tab was faster
        message = (
            f"{site.name} wants to check that a person is there. Answer the question in the "
            "browser window. The scan then goes on by itself."
        )
        site.question = question = _Question(tab)
        tab.on("response", question.note)
        site.blocks.append(message)
        site.pace.refused()
        self._remember_paces()
        await self._show(tab)

    def _blocked(self, site: _Site, message: str) -> Blocked:
        return Blocked(site.name, message, answered=partial(self._answered, site))

    async def _answered(self, site: _Site) -> bool:
        """Whether the user has dealt with the question. Looks only at the page that is open."""
        question = site.question
        if question is None or question.status is None or question.tab.is_closed():
            return False
        try:
            async with asyncio.timeout(5.0):
                text = await question.tab.evaluate(_VISIBLE_TEXT)
        except Exception:  # the next page is just loading
            return False
        return bool(text.strip()) and not looks_blocked(question.status, question.tab.url, text)

    def show_question(self) -> None:
        """Bring the window to the front, with a site's question if there is one. Any thread."""
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._show_first)

    def _show_first(self) -> None:
        tabs = [s.question.tab for s in self._sites.values() if s.question is not None]
        tabs += self._context.pages if self._context is not None else []
        if tab := next((t for t in tabs if not t.is_closed()), None):
            self._showing = asyncio.create_task(self._show(tab))

    def _remember_paces(self) -> None:
        if self._paces is not None:
            self._paces.save({name: site.pace for name, site in self._sites.items()})

    def _tell(self, site: str, page: LoadedPage, blocked: bool) -> None:
        if self.observer is not None:
            self.observer(site, page, blocked)

    @staticmethod
    async def _wait(tab: Page, ready: str, site: str) -> None:
        """Wait for the page's content. Google may ask about cookies first: the answer is no."""
        content = tab.locator(ready).first
        timeout = _READY_TIMEOUT.get(site, 12.0) * 1000
        if site == GOOGLE:
            refuse = tab.get_by_role("button", name=_REFUSE_COOKIES).first
            await content.or_(refuse).first.wait_for(state="attached", timeout=timeout)
            if await refuse.is_visible():
                await refuse.click(timeout=timeout)
        await content.wait_for(state="attached", timeout=timeout)

    @staticmethod
    async def _wait_for_all(tab: Page, ready: str) -> None:
        end, before = time.monotonic() + GROW_TIMEOUT, -1
        while (now := await tab.locator(ready).count()) != before and time.monotonic() < end:
            before = now
            await asyncio.sleep(GROW_PAUSE)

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

    async def _tab(self, site: _Site) -> Page:
        """A free tab of the site. The question goes first: a page that loads now replaces it."""
        async with self._starting:
            if self._context is None:
                await self._start()
            assert self._context is not None
            if (question := site.question) is not None:
                site.question = None
                question.tab.remove_listener("response", question.note)
                site.idle.append(question.tab)
            while site.idle:
                if not (tab := site.idle.pop()).is_closed():
                    return tab
            # The browser opens with one empty tab.
            free = [
                p
                for p in self._context.pages
                if p not in self._known_tabs and p.url == "about:blank"
            ]
            tab = free[0] if free else await self._context.new_page()
            self._known_tabs.add(tab)
            return tab

    async def _start(self) -> None:
        from playwright.async_api import Error, async_playwright

        profile = self._profile or data_dir() / "browser"
        profile.mkdir(parents=True, exist_ok=True)
        self._loop = asyncio.get_running_loop()
        if self._playwright is None:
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
            context.on("close", self._forget)
            self._context = context
            return
        await self._stop()
        raise NotConfigured(
            "No browser could be started. SourceFinder needs Microsoft Edge or Google Chrome, "
            f"and only one SourceFinder may run at a time. ({problem})"
        )

    def _forget(self, context: BrowserContext | None = None) -> None:
        """The window is gone. A late message about an older window changes nothing."""
        if context is not None and context is not self._context:
            return
        self._context = None
        self._known_tabs.clear()
        for site in self._sites.values():
            site.idle.clear()
            site.question = None

    async def _window_closed(self, tab: Page | None) -> None:
        """After a tab has gone: whether only the tab was closed or the whole window."""
        async with self._starting:
            context = self._context
            if context is None or (tab is not None and tab.context is not context):
                return
            if tab is None or not context.pages:
                self._forget(context)
                with contextlib.suppress(Exception):
                    await context.close()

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
        await self._tab(self._site("check"))
        assert self._context is not None
        browser = self._context.browser
        return browser.version if browser else "unknown version"

    async def close(self) -> None:
        self._remember_paces()
        async with self._starting:
            await self._stop()


# The listing source and the searches of a scan share one window.
_shared: Browser | None = None
_users = 0


def acquire(config: AppConfig) -> Browser:
    global _shared, _users
    if _shared is None:
        shortest = config.browser
        _shared = Browser(
            {
                EBAY: shortest.ebay_pause,
                AMAZON: shortest.amazon_pause,
                GOOGLE: shortest.google_pause,
            },
            first_delays=FIRST_PAUSE,
            paces=PaceFile(data_dir() / "pace.json"),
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


def show_window() -> None:
    """Bring the browser window to the front. May be called from any thread."""
    if _shared is not None:
        _shared.show_question()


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
