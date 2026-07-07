"""Лёгкая защита от отладчика: IsDebuggerPresent + timing check."""

from __future__ import annotations

import functools
import time

from lingo.core.logging import get_logger

logger = get_logger(__name__)


def check_debugger() -> bool:
    try:
        import ctypes
        return ctypes.windll.kernel32.IsDebuggerPresent() != 0
    except Exception:
        return False


def timing_check(threshold: float = 5.0):
    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            start = time.perf_counter()
            result = func(*args, **kwargs)
            elapsed = time.perf_counter() - start
            if elapsed > threshold:
                logger.warning("Slow execution in %s: %.2fs", func.__name__, elapsed)
            return result
        return wrapper
    return decorator
