"""Polling helper shared by the bot and the targets."""

from __future__ import annotations

import threading
import time
from typing import Callable


def wait_until(condition: Callable[[], bool], timeout: float,
               stop_event: threading.Event, interval: float = 0.1) -> bool:
    """Check `condition` every `interval` seconds until it is true.

    Returns True as soon as the condition is true, and False when `timeout`
    seconds have passed or `stop_event` is set. The condition is always checked
    at least once, also with a timeout of 0. Waiting uses `stop_event.wait()`,
    so a stop request (e.g. SIGTERM) ends the wait at once.
    """
    deadline = time.monotonic() + timeout
    while True:
        if condition():
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0 or stop_event.wait(min(interval, remaining)):
            return False
