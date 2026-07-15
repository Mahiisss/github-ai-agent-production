"""
Error handling utilities — the backbone of "never crash".

Provides:
  - @retry decorator: auto-retries failed operations (network, API calls)
  - AgentError: clean custom exception
  - safe_run: wraps risky operations and returns a result dict instead of crashing
"""
import time
import functools
from utils.logger import get_logger

log = get_logger(__name__)


class AgentError(Exception):
    """Custom exception for known, handled agent failures."""
    def __init__(self, message: str, stage: str = "unknown"):
        self.message = message
        self.stage = stage
        super().__init__(f"[{stage}] {message}")


def retry(max_attempts: int = 3, delay: float = 2.0, backoff: float = 2.0,
          exceptions: tuple = (Exception,)):
    """
    Decorator that retries a function if it raises an exception.

    Args:
        max_attempts - how many times to try total
        delay        - initial wait between retries (seconds)
        backoff      - multiplier for delay each retry (2 = double each time)
        exceptions   - which exception types to retry on

    Usage:
        @retry(max_attempts=3, delay=2)
        def call_api():
            ...
    """
    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            current_delay = delay
            last_exception = None

            for attempt in range(1, max_attempts + 1):
                try:
                    return func(*args, **kwargs)
                except exceptions as e:
                    last_exception = e
                    if attempt < max_attempts:
                        log.warning(
                            f"{func.__name__} failed (attempt {attempt}/{max_attempts}): {e}. "
                            f"Retrying in {current_delay}s..."
                        )
                        time.sleep(current_delay)
                        current_delay *= backoff
                    else:
                        log.error(
                            f"{func.__name__} failed after {max_attempts} attempts: {e}"
                        )

            # All attempts exhausted
            if last_exception is not None:
                raise last_exception
            raise AgentError(
                f"{func.__name__} failed: max_attempts must be >= 1", stage="retry"
            )

        return wrapper
    return decorator


def safe_run(func, *args, stage: str = "unknown", **kwargs) -> dict:
    """
    Runs a function and ALWAYS returns a result dict — never crashes.

    Returns:
        { "success": True,  "data": <result> }
        { "success": False, "error": "<message>", "stage": "<stage>" }

    Usage:
        result = safe_run(clone_repo, owner, name, token, stage="clone")
        if result["success"]:
            repo_path = result["data"]
    """
    try:
        data = func(*args, **kwargs)
        return {"success": True, "data": data}
    except AgentError as e:
        log.error(f"AgentError in {stage}: {e.message}")
        return {"success": False, "error": e.message, "stage": e.stage}
    except Exception as e:
        log.error(f"Unexpected error in {stage}: {e}")
        return {"success": False, "error": str(e), "stage": stage}
