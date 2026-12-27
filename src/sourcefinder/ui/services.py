"""Everything the window needs besides the controller, in one place so that tests can swap it."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from sourcefinder.config import AppConfig
from sourcefinder.interfaces import ImageFetcher
from sourcefinder.models import Listing


class SelfTestReport(Protocol):
    text: str
    #: A zip file with the report and copies of pages.
    archive: Path


@dataclass(frozen=True)
class Services:
    fetcher: ImageFetcher
    #: Label and browser address of every free search for a product, best first.
    search_links: Callable[[Listing], list[tuple[str, str]]]
    #: The ASIN in copied text, if there is one.
    copied_asin: Callable[[str], str | None]
    #: Store, settings, callback for progress (text, share from 0 to 1) and the event that cancels.
    #: Blocks until the test is over.
    self_test: Callable[
        [str, AppConfig, Callable[[str, float], None], threading.Event], SelfTestReport
    ]
    #: Write everything that helps to find a problem to one file.
    save_log: Callable[[AppConfig], Path]
    #: Bring the browser window of the running scan to the front.
    show_browser: Callable[[], None] = lambda: None
