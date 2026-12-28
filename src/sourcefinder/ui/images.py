"""Loads the few product pictures the review panel shows. Nothing is written to disk."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, QSize, Qt, Signal, Slot
from PySide6.QtGui import QImage, QImageReader

from sourcefinder.interfaces import ImageFetcher

log = logging.getLogger(__name__)

EDGE = 480
MAX_SOURCE_EDGE = 12_000
CACHED = 120


def decode(data: bytes) -> QImage | None:
    """Turn untrusted bytes into a small picture, or None. Oversized pictures are not decoded."""
    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer)
    reader.setDecideFormatFromContent(True)
    reader.setAutoTransform(True)
    size = reader.size()
    if not size.isValid() or max(size.width(), size.height()) > MAX_SOURCE_EDGE:
        return None
    if max(size.width(), size.height()) > EDGE:
        reader.setScaledSize(size.scaled(QSize(EDGE, EDGE), Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    return None if image.isNull() else image


class ImageLoader(QObject):
    _loaded = Signal(str, object)

    def __init__(self, fetcher: ImageFetcher, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._fetcher = fetcher
        self._cache: OrderedDict[str, QImage | None] = OrderedDict()
        self._waiting: dict[str, list[Callable[[QImage | None], None]]] = {}
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._loop.run_forever, name="ui-images", daemon=True
        )
        self._thread.start()
        self._loaded.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    def request(self, url: str, done: Callable[[QImage | None], None]) -> None:
        if url in self._cache:
            self._cache.move_to_end(url)
            done(self._cache[url])
            return
        first = url not in self._waiting
        self._waiting.setdefault(url, []).append(done)
        if first:
            asyncio.run_coroutine_threadsafe(self._fetch(url), self._loop)

    async def _fetch(self, url: str) -> None:
        image: QImage | None = None
        try:
            data = await asyncio.wait_for(self._fetcher.fetch(url), 20)
            image = decode(data) if data else None
        except Exception as error:  # a missing picture must never break the review
            log.info("Picture not loaded: %s", type(error).__name__)
        self._loaded.emit(url, image)

    @Slot(str, object)
    def _deliver(self, url: str, image: Any) -> None:
        self._cache[url] = image
        while len(self._cache) > CACHED:
            self._cache.popitem(last=False)
        for done in self._waiting.pop(url, []):
            done(image)

    def close(self) -> None:
        if not self._thread.is_alive():
            return
        self._loaded.disconnect(self._deliver)

        async def finish() -> None:
            others = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
            for task in others:
                task.cancel()
            await asyncio.gather(*others, return_exceptions=True)
            await self._fetcher.aclose()

        try:
            asyncio.run_coroutine_threadsafe(finish(), self._loop).result(3)
        except Exception as error:
            log.info("Picture loader did not close cleanly: %s", type(error).__name__)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(3)
