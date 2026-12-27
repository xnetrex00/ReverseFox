"""Collect single requests into batches."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable


class Batcher[I, O]:
    """``await submit(item)`` returns the item's result; ``run`` only ever sees batches.

    A batch starts when ``size`` items wait or the oldest has waited ``delay`` seconds. While
    ``parallel`` batches are busy, new items pile up into the next one.
    """

    def __init__(
        self,
        run: Callable[[list[I]], Awaitable[list[O]]],
        size: int,
        delay: float,
        parallel: int,
    ) -> None:
        self._run = run
        self._size = max(1, size)
        self._delay = delay
        self._slots = asyncio.Semaphore(parallel)
        self._waiting: list[tuple[I, asyncio.Future[O]]] = []
        self._timer: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    async def submit(self, item: I) -> O:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[O] = loop.create_future()
        self._waiting.append((item, future))
        if len(self._waiting) >= self._size:
            self._flush()
        elif self._timer is None:
            self._timer = loop.call_later(self._delay, self._flush)
        return await future

    def _flush(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        task = asyncio.create_task(self._work())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _work(self) -> None:
        async with self._slots:
            while self._waiting:
                batch, self._waiting = self._waiting[: self._size], self._waiting[self._size :]
                batch = [(item, future) for item, future in batch if not future.done()]
                if not batch:
                    continue
                try:
                    results = await self._run([item for item, _ in batch])
                    if len(results) != len(batch):
                        raise RuntimeError(f"{len(results)} results for {len(batch)} items")
                except Exception as exc:
                    for _, future in batch:
                        if not future.done():
                            future.set_exception(exc)
                else:
                    for (_, future), result in zip(batch, results, strict=True):
                        if not future.done():
                            future.set_result(result)

    async def aclose(self) -> None:
        """Cancel what has not started and wait for what has."""
        if self._timer is not None:
            self._timer.cancel()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
