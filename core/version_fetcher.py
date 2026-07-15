"""
Version Fetcher — gets the real latest version of packages from PyPI / NPM.

Production features:
  - Retry on network failure
  - Handles unknown packages gracefully
  - Smart version comparison (not just string equality)
  - Works for both Python and Node.js
"""
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed

from config import config
from utils.logger import get_logger
from utils.error_handler import retry

log = get_logger(__name__)

NODE_FRAMEWORKS = ["node", "express", "javascript", "react", "vue", "next", "nest"]
MAX_PARALLEL_LOOKUPS = 8   # don't hammer registries with unlimited concurrency


@retry(max_attempts=config.MAX_RETRIES, delay=1.0,
       exceptions=(requests.RequestException,))
def _fetch_pypi(package: str) -> str:
    """Get latest version from PyPI."""
    resp = requests.get(f"https://pypi.org/pypi/{package}/json", timeout=10)
    if resp.status_code == 200:
        return resp.json()["info"]["version"]
    return "unknown"


@retry(max_attempts=config.MAX_RETRIES, delay=1.0,
       exceptions=(requests.RequestException,))
def _fetch_npm(package: str) -> str:
    """Get latest version from NPM."""
    resp = requests.get(f"https://registry.npmjs.org/{package}/latest", timeout=10)
    if resp.status_code == 200:
        return resp.json().get("version", "unknown")
    return "unknown"


def get_latest_version(package: str, framework: str = "Python") -> str:
    """
    Get the latest version of a package.
    Picks PyPI or NPM based on framework.
    Returns 'unknown' if it can't be found (never crashes).
    """
    framework = framework.lower()

    try:
        if any(x in framework for x in NODE_FRAMEWORKS):
            return _fetch_npm(package)
        return _fetch_pypi(package)
    except Exception as e:
        log.warning(f"Could not fetch latest version for {package}: {e}")
        return "unknown"


def _normalize(version: str) -> tuple:
    """
    Convert a version string to a comparable tuple.
    '1.20.0' -> (1, 20, 0). Handles non-numeric gracefully.
    """
    parts = []
    for p in version.replace("v", "").split("."):
        num = "".join(c for c in p if c.isdigit())
        parts.append(int(num) if num else 0)
    return tuple(parts)


def is_outdated(current: str, latest: str) -> bool:
    """
    True if 'latest' is newer than 'current'.
    Uses numeric comparison, not string comparison.
    """
    if latest == "unknown" or current == "unknown":
        return False
    try:
        return _normalize(latest) > _normalize(current)
    except Exception:
        # Fallback to string inequality
        return latest != current


def get_outdated_packages(packages: dict, framework: str = "Python") -> list:
    """
    Check each package and return a list of outdated ones.
    Checks are done in parallel (bounded concurrency) since these are
    independent network calls to PyPI/NPM — this is much faster than
    checking packages one at a time when there are many dependencies.

    Input:  { "fastapi": "0.89", "requests": "2.28" }
    Output: [ { "package": "fastapi", "current_version": "0.89",
                "latest_version": "0.137.0" }, ... ]
    """
    outdated = []

    def _check(package: str, current_version: str):
        latest = get_latest_version(package, framework)
        return package, current_version, latest

    with ThreadPoolExecutor(max_workers=MAX_PARALLEL_LOOKUPS) as pool:
        futures = [
            pool.submit(_check, package, current_version)
            for package, current_version in packages.items()
        ]
        for future in as_completed(futures):
            try:
                package, current_version, latest = future.result()
            except Exception as e:
                log.warning(f"Version check failed unexpectedly: {e}")
                continue

            if latest == "unknown":
                log.warning(f"Skipping {package} — could not fetch latest version")
                continue

            if is_outdated(current_version, latest):
                log.info(f"{package}: {current_version} -> {latest} (outdated)")
                outdated.append({
                    "package": package,
                    "current_version": current_version,
                    "latest_version": latest,
                })
            else:
                log.info(f"{package}: {current_version} (up to date)")

    return outdated
