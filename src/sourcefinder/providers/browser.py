"""One real browser on the user's computer, controlled by the app.

It opens public pages with a pause between them, never signs in and does not hide that it is
automated. Three kinds of trouble are told apart:

- A question for the user, such as a CAPTCHA: the app stops asking the site, the window comes to
  the front and ``Blocked`` is raised. The user may answer there, and the app notices it.
- A refusal (HTTP 403 or 429): one minute of rest, at the second one in a row a long one.
- An error page: usually gone at the next try. Only several in a row make the site rest.

Each of them slows the site's pace down. Nothing here tries to get around a block.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import sys
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn
from urllib.parse import urlsplit

from ..config import AppConfig, data_dir
from ..interfaces import (
    Blocked,
    NotConfigured,
    PageFailed,
    ProviderError,
    ProviderUnavailable,
    RateLimited,
)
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
AUTOMATIC = ("edge", "chrome")


@dataclass(frozen=True, slots=True)
class _Program:
    title: str
    #: Below one of the folders in which Windows keeps programs.
    path: str
    #: Its name in Playwright, which does not know Brave.
    channel: str | None
    #: Every browser needs a profile of its own.
    profile: str


PROGRAMS = {
    "edge": _Program(
        "Microsoft Edge", "Microsoft/Edge/Application/msedge.exe", "msedge", "browser"
    ),
    "chrome": _Program(
        "Google Chrome", "Google/Chrome/Application/chrome.exe", "chrome", "browser-chrome"
    ),
    "brave": _Program(
        "Brave", "BraveSoftware/Brave-Browser/Application/brave.exe", None, "browser-brave"
    ),
}
_PROGRAM_FOLDERS = ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")

EBAY, AMAZON, GOOGLE = "eBay", "Amazon", "Google"
#: Tabs per site. Pages start one after another, but a slow one does not hold up the next.
LANES = {EBAY: 2, AMAZON: 3, GOOGLE: 2}
#: Seconds from one page to the next at the beginning. The pace then adapts to the site.
FIRST_PAUSE = {EBAY: 5.0, AMAZON: 5.0, GOOGLE: 12.0}
#: How long the content may take to appear. Only Google builds its page after loading it.
_READY_TIMEOUT = {EBAY: 4.0, AMAZON: 4.0, GOOGLE: 12.0}

#: First pauses in seconds. The engine doubles them each time the site does the same again.
_REST_AFTER_QUESTION, _REST_AFTER_REFUSALS, _REST_AFTER_ERRORS = 300.0, 600.0, 300.0
#: The first refusal in a row, unless the site itself names a time.
_REST_AFTER_REFUSAL, _LONGEST_REST = 60.0, 3600.0
#: Times the number of error pages in a row.
_REST_AFTER_ERROR = 5.0
#: Error pages in a row that count as trouble of the site, not of single pages. Pages that load
#: side by side count once.
_ERRORS_IN_A_ROW = 4
#: A page that has failed this often says nothing about the rest of the site.
_TRIES_PER_PAGE = 3
#: One line about good pages in the log for this many of them.
_LOG_EVERY = 50

_LOOK = "() => [document.title, document.body ? document.body.innerText : '']"

_QUESTION_PATH = re.compile(r"^/sorry/|captcha|splashui|/errors/validate", re.IGNORECASE)
_QUESTION_TEXT = re.compile(
    r"captcha|ungewöhnlichen datenverkehr|unusual traffic|pardon our interruption"
    r"|geben sie die (?:unten )?angezeigten zeichen|enter the characters you see"
    r"|kein roboter|not a robot|weiter shoppen|continue shopping"
    r"|checking your browser|browser wird überprüft|sicherheitsüberprüfung|security measure",
    re.IGNORECASE,
)
_REFUSAL_TEXT = re.compile(r"zugriff verweigert|access denied", re.IGNORECASE)
_ERROR_TITLE = re.compile(r"^\s*(?:fehlerseite|error page)\b", re.IGNORECASE)
_ERROR_TEXT = re.compile(
    r"fehler ist aufgetreten|ist ein fehler aufgetreten|something went wrong|schief ?gelaufen"
    r"|service unavailable|internal server error|bad gateway|gateway time-?out"
    r"|temporarily unavailable|vorübergehend nicht (?:verfügbar|erreichbar)"
    r"|technische[ns]? (?:problem|schwierigkeit|störung)",
    re.IGNORECASE,
)
#: How Chromium reports an error status without any page.
_NO_CONTENT = "ERR_HTTP_RESPONSE_CODE_FAILURE"
#: Such pages say little else. Longer pages may contain these words by chance.
_SHORT = 2500
_REFUSE_COOKIES = re.compile(r"^(alle ablehnen|reject all)$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class LoadedPage:
    url: str
    status: int
    html: str


class Answer(StrEnum):
    """What a site sent back. The names appear in the log."""

    PAGE = "page"
    QUESTION = "question for the user"
    REFUSAL = "refusal"
    ERROR = "error page"


def judge(status: int, url: str, text: str, title: str = "") -> tuple[Answer, str]:
    """The kind of page and the words that gave it away."""
    short = text if len(text) < _SHORT else ""
    if match := _QUESTION_PATH.search(urlsplit(url).path) or _QUESTION_TEXT.search(short):
        return Answer.QUESTION, match[0]
    match = _REFUSAL_TEXT.search(short)
    if match or status in (403, 429):
        return Answer.REFUSAL, match[0] if match else ""
    # An offer that is gone has an error page, too, but with HTTP 404.
    match = _ERROR_TITLE.search(title) or _ERROR_TEXT.search(short)
    if status >= 500 or (match and status < 400):
        return Answer.ERROR, match[0] if match else ""
    return Answer.PAGE, ""


def _kind(url: str) -> str:
    """For the log, which should not name products."""
    path = urlsplit(url).path
    if "/itm/" in path or "/dp/" in path or "/gp/product" in path:
        return "product page"
    if path == "/s" or path.startswith(("/sch/", "/str/", "/usr/")):
        return "list"
    return "/" + path.strip("/").partition("/")[0]


def _reason(message: str) -> str:
    """Playwright's first line. The address in it would say what was searched for."""
    return message.splitlines()[0].partition(" at http")[0]


def _span(seconds: float) -> str:
    return f"{seconds / 60:.0f} min" if seconds >= 120 else f"{seconds:.0f} s"


def _copy(block: Blocked) -> Blocked:
    """Raising one object again and again would grow its traceback."""
    return Blocked(block.site, str(block), block.retry_after, block.answered, block.asks)


class _Visit:
    """One page load."""

    def __init__(self, url: str, started: float, ready: str, response: Response | None) -> None:
        self.url = url
        self.started = started
        #: Selector of the content.
        self.ready = ready
        self.status = response.status if response else 200
        after = response.headers.get("retry-after", "") if response else ""
        #: The site's own wish, in seconds.
        self.retry_after = float(after) if after.isdecimal() else 0.0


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
        #: No page since the browser was started.
        self.fresh = True
        #: Not set while the first page is on its way.
        self.first_answered = asyncio.Event()
        self.first_answered.set()
        self.idle: list[Page] = []
        self.question: _Question | None = None
        #: One for each time the site was given a long rest.
        self.blocks: list[Blocked] = []
        #: In a row, without a good page in between.
        self.refusals = self.errors = 0
        #: How often each address led to trouble.
        self.failed: Counter[str] = Counter()
        #: When the last trouble was noted. Pages that started before belong to it.
        self.noted = 0.0
        #: Good pages and the seconds they took to load, since the last trouble and in all.
        self.good = self.total = 0
        self.since = time.monotonic()
        self.loading: list[float] = []

    def answered_well(self, seconds: float) -> None:
        if self.noted and not self.good:
            log.info("%s answers again after %s", self.name, _span(time.monotonic() - self.noted))
            self.since = time.monotonic()
        self.refusals = self.errors = 0
        self.good += 1
        self.total += 1
        self.pace.went_well()
        self.loading.append(seconds)
        if len(self.loading) >= _LOG_EVERY:
            log.info(
                "%s: %d good pages, %d since the last trouble %s ago; loading %.1f s, pause %.1f s",
                self.name,
                self.total,
                self.good,
                _span(time.monotonic() - self.since),
                sum(self.loading) / len(self.loading),
                self.pace.seconds,
            )
            self.loading.clear()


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
        program: str = "auto",
    ) -> None:
        """``delays`` are the shortest pauses per site, ``first_delays`` those at the beginning.

        ``paces`` remembers between two starts of the app what a site did not tolerate.
        """
        self._delays = delays
        self._first_delays = first_delays or {}
        self._paces = paces
        self._profile = profile
        self._executable = executable  # tests run a bundled Chromium
        self._programs = (program,) if program in PROGRAMS else AUTOMATIC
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
                raise _copy(at.blocks[-1])

        async with at.lanes:
            async with at.turn:
                # A browser that has just started may hold its first pages back for seconds and then
                # request them all at once. So the first page goes alone.
                await at.first_answered.wait()
                stop_if_blocked()
                # Trouble on another tab may put the start off while this one waits.
                while (wait := at.next_start - time.monotonic()) > 0:
                    await asyncio.sleep(min(wait, 1.0))
                    stop_if_blocked()
                # Opening a tab takes time, which must not count as part of the pause.
                tab = await self._tab_or_raise(at)
                at.next_start = time.monotonic() + at.pace.seconds
                if at.fresh:
                    at.fresh = False
                    at.first_answered.clear()
            return await self._load(at, tab, url, ready, grows)

    async def _tab_or_raise(self, site: _Site) -> Page:
        from playwright.async_api import Error

        try:
            return await self._tab(site)
        except Error as exc:
            log.info("%s: no tab: %s", site.name, exc.message.splitlines()[0])
            await self._window_closed(None)
            raise ProviderUnavailable("The browser window was closed") from exc

    async def _load(self, site: _Site, tab: Page, url: str, ready: str, grows: bool) -> LoadedPage:
        from playwright.async_api import Error, TimeoutError

        name, started = site.name, time.monotonic()
        try:
            self.loads[name] = self.loads.get(name, 0) + 1
            try:
                response = await tab.goto(
                    url, wait_until="domcontentloaded", timeout=LOAD_TIMEOUT * 1000
                )
            finally:
                loaded = time.monotonic()
                if not site.first_answered.is_set():
                    site.next_start = max(site.next_start, loaded + site.pace.seconds)
                    site.first_answered.set()
            visit = _Visit(url, started, ready, response)
            await self._check(site, tab, visit)
            try:
                await self._wait(tab, ready, name)
                if grows:
                    await self._wait_for_all(tab, ready)
            except TimeoutError:
                log.info(
                    "%s: %s (HTTP %s) without the expected content", name, _kind(url), visit.status
                )
            # Trouble may also show after the page has started to load.
            await self._check(site, tab, visit)
            page = LoadedPage(tab.url, visit.status, await tab.content())
            site.answered_well(loaded - started)
            self._tell(name, page, blocked=False)
            return page
        except TimeoutError as exc:
            if started >= site.noted:
                site.noted = time.monotonic()
                site.pace.strained()
            log.info("%s: %s did not load in %.0f s", name, _kind(url), LOAD_TIMEOUT)
            raise ProviderUnavailable(f"{name} did not answer in time") from exc
        except Error as exc:
            log.info("%s: %s failed: %s", name, _kind(url), _reason(exc.message))
            if _NO_CONTENT in exc.message:
                visit = _Visit(url, started, ready, None)
                visit.status = 500  # the browser tells only that it was 400 or more
                await self._object(site, tab, visit, Answer.ERROR, "")
            if tab.is_closed():
                await self._window_closed(tab)
                raise ProviderUnavailable("The browser window was closed") from exc
            raise ProviderUnavailable(f"{name} cannot be reached") from exc
        finally:
            if site.question is None or site.question.tab is not tab:
                site.idle.append(tab)

    @staticmethod
    async def _judge(tab: Page, status: int) -> tuple[Answer, str]:
        title, text = await tab.evaluate(_LOOK)
        return judge(status, tab.url, text, title)

    async def _check(self, site: _Site, tab: Page, visit: _Visit) -> None:
        """Return if this is a page to be read. Otherwise raise what the engine should do."""
        answer, words = await self._judge(tab, visit.status)
        if answer is Answer.PAGE:
            return
        if answer is Answer.ERROR and visit.status < 400 and not _ERROR_TITLE.search(words):
            # Words alone prove little if the content is there and says something else.
            content = await tab.locator(visit.ready).all_text_contents()
            if content and not any(_ERROR_TEXT.search(text) for text in content):
                return
        if answer is Answer.QUESTION and await self._passes(site, tab, visit):
            return
        await self._object(site, tab, visit, answer, words)

    async def _object(
        self, site: _Site, tab: Page, visit: _Visit, answer: Answer, words: str
    ) -> NoReturn:
        """Note the trouble, and raise what the engine should do about it."""
        now = time.monotonic()
        log.warning(
            "%s: %s instead of a %s (HTTP %s, %r) after %d good pages in %s; pause %.1f s",
            site.name,
            answer,
            _kind(visit.url),
            visit.status,
            words,
            site.good,
            _span(now - site.since),
            site.pace.seconds,
        )
        html = ""
        with contextlib.suppress(Exception):  # after an answer without a page there is none
            html = await tab.content()
        self._tell(site.name, LoadedPage(tab.url, visit.status, html), blocked=True)
        first = visit.started >= site.noted  # not one of several that failed together
        if first:
            site.noted, site.good, site.since = now, 0, now
            site.loading.clear()
        if answer is Answer.QUESTION:
            await self._stop_asking(site, tab)
            raise _copy(site.blocks[-1])
        site.failed[visit.url] += 1
        if first:
            site.pace.strained()
        if site.failed[visit.url] > _TRIES_PER_PAGE:
            raise PageFailed(f"{site.name} shows an error page (HTTP {visit.status})")
        raise self._rest(site, visit, answer, first)

    def _rest(self, site: _Site, visit: _Visit, answer: Answer, first: bool) -> ProviderError:
        """After a refusal or an error page: a short pause, or a long one if they pile up."""
        name = site.name
        if answer is Answer.REFUSAL:
            site.refusals += first
            message = f"{name} refuses access at the moment (HTTP {visit.status})"
            rest = min(_LONGEST_REST, max(_REST_AFTER_REFUSAL, visit.retry_after))
            soon: ProviderError = RateLimited(rest, message)
            enough, long = site.refusals >= 2, max(rest, _REST_AFTER_REFUSALS)
        else:
            site.errors += first
            message = f"{name} shows an error page (HTTP {visit.status})"
            rest = _REST_AFTER_ERROR * site.errors
            soon = PageFailed(message)
            enough, long = site.errors >= _ERRORS_IN_A_ROW, _REST_AFTER_ERRORS
            if enough:
                message = f"{name} shows only error pages at the moment"
        if not enough:
            site.next_start = max(site.next_start, time.monotonic() + rest)
            return soon
        if first:
            message += ". There is nothing you need to do."
            self._block(site, Blocked(name, message, long, asks=False))
        return _copy(site.blocks[-1])

    async def _passes(self, site: _Site, tab: Page, visit: _Visit) -> bool:
        """Give a check that needs no answer the time to finish."""
        from playwright.async_api import TimeoutError

        async with site.turn:  # no further page starts until this is clear
            if site.question is not None:
                return False
            with contextlib.suppress(TimeoutError):
                await tab.locator(visit.ready).first.wait_for(
                    state="attached", timeout=_PASSES_BY_ITSELF * 1000
                )
                if (await self._judge(tab, 200))[0] is Answer.PAGE:
                    log.info("%s: a check has passed by itself", site.name)
                    visit.status = 200
                    site.pace.strained()
                    return True
        return False

    async def _stop_asking(self, site: _Site, tab: Page) -> None:
        if site.question is not None:
            return  # another tab was faster
        site.question = question = _Question(tab)
        tab.on("response", question.note)
        message = (
            f"{site.name} wants to check that a person is there. Answer the question in the "
            "browser window. The scan then goes on by itself."
        )
        answered = partial(self._answered, site)
        self._block(site, Blocked(site.name, message, _REST_AFTER_QUESTION, answered))
        await self._show(tab)

    def _block(self, site: _Site, block: Blocked) -> None:
        site.blocks.append(block)
        site.pace.refused()
        self._remember_paces()

    async def _answered(self, site: _Site) -> bool:
        """Whether the user has dealt with the question. Looks only at the page that is open."""
        question = site.question
        if question is None or question.status is None or question.tab.is_closed():
            return False
        try:
            async with asyncio.timeout(5.0):
                title, text = await question.tab.evaluate(_LOOK)
        except Exception:  # the next page is just loading
            return False
        url = question.tab.url
        return bool(text.strip()) and judge(question.status, url, text, title)[0] is Answer.PAGE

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

        self._loop = asyncio.get_running_loop()
        if self._playwright is None:
            self._playwright = await async_playwright().start()
        options: dict[str, Any] = {"headless": self._headless, "no_viewport": True}
        if not self._headless:
            options["args"] = ["--start-minimized"]
        problem = ""
        for name in self._programs:
            program = PROGRAMS[name]
            attempt: dict[str, Any] = {"channel": program.channel}
            if self._executable or program.channel is None:
                attempt = {"executable_path": self._executable or installed().get(name)}
            profile = self._profile or data_dir() / program.profile
            profile.mkdir(parents=True, exist_ok=True)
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
        titles = " or ".join(PROGRAMS[name].title for name in self._programs)
        raise NotConfigured(
            f"{titles} could not be started. Another browser can be chosen in Settings. "
            f"Only one SourceFinder may run at a time. ({problem})"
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
            site.fresh = True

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


def installed() -> dict[str, Path]:
    """The browsers on this Windows computer that the app can use, by their name in the settings."""
    folders = [Path(folder) for name in _PROGRAM_FOLDERS if (folder := os.environ.get(name))]
    return {
        name: path
        for name, program in PROGRAMS.items()
        if (path := next(filter(Path.is_file, (f / program.path for f in folders)), None))
    }


def acquire(config: AppConfig) -> Browser:
    """The browser of the scan. ``NotConfigured`` if the chosen one is missing."""
    global _shared, _users
    if _shared is None:
        shortest, chosen = config.browser, config.browser.program
        if chosen in PROGRAMS and chosen not in installed():
            raise NotConfigured(
                f"{PROGRAMS[chosen].title} is chosen in Settings, but it was not found on this "
                "computer. Install it or choose another browser in Settings, then resume the scan."
            )
        _shared = Browser(
            {
                EBAY: shortest.ebay_pause,
                AMAZON: shortest.amazon_pause,
                GOOGLE: shortest.google_pause,
            },
            first_delays=FIRST_PAUSE,
            paces=PaceFile(data_dir() / "pace.json"),
            program=chosen,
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
