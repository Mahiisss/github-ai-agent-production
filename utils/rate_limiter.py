"""
Rate Limiter — protects the API from spam/abuse.

Simple sliding-window limiter, in-memory, per client key.
Good for a single instance. (For multi-instance production behind a load
balancer, move this state to Redis — the interface stays the same.)
"""
import time
import threading

from config import config
from utils.logger import get_logger

log = get_logger(__name__)

_lock = threading.Lock()
_requests = {}   # client_key -> list of request timestamps


def check_rate_limit(client_key: str) -> tuple:
    """
    Record a request for this client and check the limit.

    Returns (allowed: bool, remaining: int, retry_after_seconds: int)
    """
    now = time.time()
    window = config.RATE_LIMIT_WINDOW_SECONDS
    limit = config.RATE_LIMIT_REQUESTS

    with _lock:
        timestamps = _requests.get(client_key, [])
        # Drop timestamps outside the window
        timestamps = [t for t in timestamps if now - t < window]

        if len(timestamps) >= limit:
            oldest = min(timestamps)
            retry_after = int(window - (now - oldest)) + 1
            _requests[client_key] = timestamps
            log.warning(f"Rate limit hit for {client_key} "
                        f"({len(timestamps)}/{limit} in {window}s)")
            return False, 0, retry_after

        timestamps.append(now)
        _requests[client_key] = timestamps
        remaining = limit - len(timestamps)
        return True, remaining, 0


def reset_rate_limits():
    """Clear all counters (for tests)."""
    with _lock:
        _requests.clear()
