"""
retry.py — Exponential backoff retry decorator for external API calls.

Handles transient failures from GitHub (rate limits, 5xx) and Groq
(rate limits, timeout) with configurable attempts, base delay, and jitter.
"""

import functools
import logging
import random
import time
from typing import Callable, Tuple, Type

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────
#  Core retry logic
# ─────────────────────────────────────────────

def with_retry(
    fn: Callable,
    *,
    max_attempts: int = 3,
    base_delay: float = 1.0,
    max_delay: float = 60.0,
    retryable_exceptions: Tuple[Type[Exception], ...] = (Exception,),
    retryable_status_codes: Tuple[int, ...] = (429, 500, 502, 503, 504),
):
    """
    Call fn with exponential backoff on retryable failures.

    Delay formula: min(base_delay * 2^attempt + jitter, max_delay)
    where jitter is a random float in [0, base_delay].

    Args:
        fn:                      Zero-argument callable to retry.
        max_attempts:            Total attempts before re-raising (default 3).
        base_delay:              Initial wait in seconds (default 1.0).
        max_delay:               Maximum wait between retries (default 60.0).
        retryable_exceptions:    Exception types that trigger a retry.
        retryable_status_codes:  HTTP status codes that trigger a retry
                                 (inspected on exc.status if present).

    Returns:
        The return value of fn on the first successful attempt.

    Raises:
        The last exception if all attempts are exhausted.
    """
    last_exc: Exception = RuntimeError("No attempts made")

    for attempt in range(max_attempts):
        try:
            return fn()
        except retryable_exceptions as exc:
            last_exc = exc

            # Check if we should retry based on HTTP status code
            status = getattr(exc, "status", None)
            if status is not None and status not in retryable_status_codes:
                # Non-retryable HTTP error — re-raise immediately
                raise

            if attempt == max_attempts - 1:
                break  # Last attempt — re-raise below

            # Compute delay with full jitter
            delay = min(base_delay * (2 ** attempt) + random.uniform(0, base_delay), max_delay)
            logger.warning(
                "Attempt %d/%d failed for %s: %s. Retrying in %.1fs...",
                attempt + 1,
                max_attempts,
                getattr(fn, "__name__", "fn"),
                str(exc)[:120],
                delay,
            )
            time.sleep(delay)

    raise last_exc


# ─────────────────────────────────────────────
#  Decorator form
# ─────────────────────────────────────────────

def retryable(
    max_attempts: int = 3,
    base_delay: float = 1.0,
    max_delay: float = 60.0,
    retryable_exceptions: Tuple[Type[Exception], ...] = (Exception,),
):
    """
    Decorator that applies exponential backoff retry to a function.

    Usage:
        @retryable(max_attempts=4, base_delay=2.0)
        def call_external_api(): ...
    """
    def decorator(fn: Callable) -> Callable:
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            return with_retry(
                lambda: fn(*args, **kwargs),
                max_attempts=max_attempts,
                base_delay=base_delay,
                max_delay=max_delay,
                retryable_exceptions=retryable_exceptions,
            )
        return wrapper
    return decorator