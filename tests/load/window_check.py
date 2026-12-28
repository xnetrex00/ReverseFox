"""The whole window at work, to find faults that close the app without an error.

    python tests/load/window_check.py browser MINUTES [edge | chrome | brave]
    python tests/load/window_check.py database FILE MINUTES

``browser``: one invented store after another in a real browser, with pictures for the image model.
``database``: a copy of the file is opened as after an update, and its first scan, one of the demo
store, is resumed. Meanwhile the table scrolls, as if somebody were looking around.
The exit code is 0 if the app was still there at the end.
"""

from __future__ import annotations

import faulthandler
import hashlib
import io
import logging
import os
import random
import shutil
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import numpy as np
from browser_soak import LocalBrowser, Shops, browser_path
from PIL import Image
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from sourcefinder.app import create_controller
from sourcefinder.config import AppConfig, data_dir
from sourcefinder.db import Store
from sourcefinder.engine import Components, Controller
from sourcefinder.matching import create_matcher
from sourcefinder.providers.amazon import AmazonSearchProvider
from sourcefinder.providers.ebay import EbayShopProvider
from sourcefinder.providers.lens import GoogleLensProvider
from sourcefinder.ui import theme
from sourcefinder.ui.garbage import GarbageCollector
from sourcefinder.ui.main_window import MainWindow
from sourcefinder.ui.real_services import create_services


class Pictures:
    """Another picture for each address, always the same one."""

    async def fetch(self, url: str) -> bytes:
        seed = int.from_bytes(hashlib.sha256(url.encode()).digest()[:4], "big")
        small = np.random.default_rng(seed).integers(0, 255, (12, 12, 3), np.uint8)
        file = io.BytesIO()
        Image.fromarray(small).resize((500, 500), Image.Resampling.BICUBIC).save(file, "JPEG")
        return file.getvalue()

    async def aclose(self) -> None: ...


def with_browser(program: str) -> Controller:
    sites, shared = Shops(), []

    def pages() -> LocalBrowser:
        if not shared:
            shared.append(
                LocalBrowser(
                    dict.fromkeys(("eBay", "Amazon", "Google"), 0.25),
                    profile=data_dir() / "profile",
                    executable=browser_path(),
                    headless=sys.platform != "win32",
                    program=program,
                )
            )
        return shared[0]

    return Controller(
        Store(data_dir() / "check.db"),
        AppConfig(),
        Components(
            lambda source, config: EbayShopProvider(config, pages(), sites.base),
            lambda source, config: [
                AmazonSearchProvider(config, pages(), sites.base),
                GoogleLensProvider(config, pages(), sites.base),
            ],
            lambda source, config: create_matcher(config, Pictures()),
            lambda config: [],
        ),
    )


def watch(controller: Controller, minutes: float, go_on: Callable[[], bool]) -> int:
    """Show the window and look around in it. ``go_on`` starts the next work, if there is any."""
    app = QApplication(sys.argv[:1])
    theme.apply_theme(app)
    GarbageCollector(app)
    window = MainWindow(controller, AppConfig(), create_services(), store_config=lambda _: None)
    window.show()
    end = time.monotonic() + minutes * 60

    def look() -> None:
        bar = window.table.verticalScrollBar()
        bar.setValue(random.randint(0, max(1, bar.maximum())))
        if time.monotonic() > end or not go_on():
            app.exit()  # not quit(), which would ask whether to end the scan

    timer = QTimer(window)
    timer.timeout.connect(look)
    timer.start(500)
    app.exec()
    found = controller.progress([scan.scan_id for scan in controller.scans()])
    controller.shutdown()
    print("Still there at the end.", found)
    return 0


def main(kind: str, *rest: str) -> int:
    faulthandler.enable()
    folder = Path(tempfile.mkdtemp())
    os.environ["SOURCEFINDER_DATA_DIR"] = str(folder)
    os.environ.setdefault("SOURCEFINDER_DEMO_DELAY", "0")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
    active: list[int] = []

    if kind == "browser":
        controller = with_browser(rest[1] if len(rest) > 1 else "auto")
        stores = iter(range(1, 800))

        def next_store() -> bool:
            progress = controller.progress(active) if active else None
            if not active or (progress and not progress.state.is_active):
                active[:] = controller.start([f"shop_{next(stores)}"])
            return True

        return watch(controller, float(rest[0]), next_store)

    shutil.copy(rest[0], folder / "sourcefinder.db")
    controller = create_controller(AppConfig())
    active[:] = [min(scan.scan_id for scan in controller.scans())]
    controller.resume(active)
    begun = time.monotonic()

    def still_running() -> bool:
        progress = controller.progress(active)
        return time.monotonic() < begun + 5 or bool(progress and progress.state.is_active)

    return watch(controller, float(rest[1]), still_running)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
