"""Pure retry calculation with exponential backoff and bounded jitter."""

from __future__ import annotations

import random
from collections.abc import Callable


def calculate_retry_delay(
    attempt_no: int,
    base_delay_seconds: float = 2.0,
    max_delay_seconds: float = 300.0,
    jitter_factor: float = 0.25,
    random_fn: Callable[[], float] = random.random,
) -> float:
    """Calculate the retry delay in seconds for a given attempt.

    Formula:
        raw_backoff = min(base_delay * 2 ** (attempt - 1), max_delay)
        jitter = raw_backoff * jitter_factor * (2 * random() - 1)
        delay = max(0.5, raw_backoff + jitter)

    Args:
        attempt_no: Current attempt count (1-indexed).
        base_delay_seconds: Initial backoff base delay.
        max_delay_seconds: Ceiling for exponential delay.
        jitter_factor: Fraction of backoff used for symmetric jitter (+/-).
        random_fn: Injectable uniform random generator in [0.0, 1.0).

    Returns:
        Delay in seconds, bounded between 0.5 and max_delay_seconds * (1 + jitter_factor).
    """
    if attempt_no <= 0:
        attempt_no = 1

    # Exponential backoff capped at max_delay
    raw_delay = min(base_delay_seconds * (2 ** (attempt_no - 1)), max_delay_seconds)

    # Symmetric jitter in [-jitter_factor, +jitter_factor]
    r = random_fn()
    jitter_fraction = jitter_factor * (2.0 * r - 1.0)
    delay = raw_delay * (1.0 + jitter_fraction)

    return max(0.5, min(delay, max_delay_seconds * (1.0 + jitter_factor)))
