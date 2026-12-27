"""The services of the running app, as opposed to the invented ones in the tests."""

from __future__ import annotations

import threading
from collections.abc import Callable

from sourcefinder.config import AppConfig
from sourcefinder.interfaces import ImageFetcher
from sourcefinder.matching.images import HttpImageFetcher
from sourcefinder.providers import asin_from_clipboard, manual_search_links
from sourcefinder.providers.browser import show_window
from sourcefinder.providers.demo import DemoImageFetcher
from sourcefinder.support import save_log
from sourcefinder.ui.services import SelfTestReport, Services


class PictureFetcher:
    """Demo pictures are drawn locally, all others come through the guarded HTTPS fetcher."""

    def __init__(self) -> None:
        self._demo = DemoImageFetcher()
        self._web: ImageFetcher = HttpImageFetcher()

    async def fetch(self, url: str) -> bytes | None:
        return await (self._demo if url.startswith("demo:") else self._web).fetch(url)

    async def aclose(self) -> None:
        await self._demo.aclose()
        await self._web.aclose()


def run_self_test(
    shop: str, config: AppConfig, progress: Callable[[str, float], None], cancel: threading.Event
) -> SelfTestReport:
    from sourcefinder.providers import selftest

    return selftest.run(shop, config, progress=progress, cancel=cancel)


def create_services() -> Services:
    return Services(
        fetcher=PictureFetcher(),
        search_links=manual_search_links,
        copied_asin=asin_from_clipboard,
        self_test=run_self_test,
        save_log=save_log,
        show_browser=show_window,
    )
