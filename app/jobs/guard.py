"""Keeps a background loop alive when one cycle gets stuck."""

import asyncio
import logging
import time
from typing import Callable

logger = logging.getLogger(__name__)


class CycleGuard:
    """Runs blocking cycles in a thread without ever blocking the loop for good.

    A cycle that takes longer than `timeout` is reported once; the loop goes on
    sleeping and the next cycle starts only after the stuck one has finished,
    so cycles never pile up or run twice at the same time.
    """

    def __init__(self, name: str, timeout: float):
        self.name = name
        self.timeout = timeout
        self._task: asyncio.Task | None = None
        self._started = 0.0
        self._reported = False

    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    async def run(self, func: Callable, *args):
        """The cycle's result, or None while a previous cycle is still running."""
        if self.busy:
            return None
        if self._task is not None:
            self._task = None
        self._reported = False
        self._started = time.monotonic()
        self._task = asyncio.ensure_future(asyncio.to_thread(func, *args))
        done, _ = await asyncio.wait({self._task}, timeout=self.timeout)
        if not done:
            self._report()
            return None
        task, self._task = self._task, None
        return task.result()

    def _report(self) -> None:
        if not self._reported:
            self._reported = True
            logger.warning(
                "%s: a cycle is running for over %.0f s; the loop goes on and the next cycle "
                "waits for it to finish.", self.name, self.timeout)
