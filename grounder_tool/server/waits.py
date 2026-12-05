"""Condition-based waiting used by every server adapter and traversal loop."""

from __future__ import annotations

import time
from collections.abc import Callable

POLL_INTERVAL_SECONDS = 0.1


def wait_until[T](
    predicate: Callable[[], T | None | bool],
    timeout: float,
    *,
    interval: float = POLL_INTERVAL_SECONDS,
) -> T | None:
    """Poll `predicate` until it returns a truthy value or `timeout` seconds elapse.

    The final truthy predicate value is returned. A timeout returns None rather than raising so callers can
    choose whether the condition is required or merely a freshness hint. There are no fixed sleeps outside
    this helper: the sleep is always bounded by the remaining deadline.
    """
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        value = predicate()
        if value:
            return value  # type: ignore[return-value]
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        time.sleep(min(interval, remaining))
