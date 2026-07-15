"""
Repo Lock — prevents two jobs from working on the same repo at once.

If two requests arrive for the same owner/repo simultaneously, the second is
rejected with a clear message instead of both jobs corrupting each other's
clone / branches.

In-memory (single instance). For multi-instance production, replace with a
Redis/PostgreSQL advisory lock — the interface stays the same.
"""
import threading
from contextlib import contextmanager

from utils.logger import get_logger

log = get_logger(__name__)

_registry_lock = threading.Lock()
_active_repos = set()   # {"owner/name", ...}


class RepoBusyError(Exception):
    """Raised when a job is already running for this repo."""
    pass


@contextmanager
def repo_lock(owner: str, name: str):
    """
    Acquire an exclusive lock for a repo. Usage:

        with repo_lock("owner", "repo"):
            ... do the whole job ...

    Raises RepoBusyError immediately if the repo is already being worked on.
    Always releases the lock, even if the job crashes.
    """
    key = f"{owner}/{name}".lower()

    with _registry_lock:
        if key in _active_repos:
            log.warning(f"Repo busy: {key} — rejecting concurrent job")
            raise RepoBusyError(
                f"A job is already running for {key}. Try again when it finishes."
            )
        _active_repos.add(key)
        log.info(f"Repo locked: {key}")

    try:
        yield
    finally:
        with _registry_lock:
            _active_repos.discard(key)
            log.info(f"Repo unlocked: {key}")


def get_active_repos() -> list:
    """List repos currently being worked on (for /metrics)."""
    with _registry_lock:
        return sorted(_active_repos)
