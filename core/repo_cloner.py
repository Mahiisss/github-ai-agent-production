"""
Repo Cloner — clones a GitHub repo locally, safely.

Production features:
  - Retry on network failure
  - Windows-safe cleanup (handles locked .git files)
  - Configurable clone location
  - Timeout protection
  - Clear errors
"""
import os
import stat
import shutil
import subprocess
import tempfile
from typing import Optional

from config import config
from utils.logger import get_logger
from utils.error_handler import retry, AgentError

log = get_logger(__name__)


def _get_clone_dir(repo_owner: str, repo_name: str) -> str:
    """Decide where to clone — uses config or system temp."""
    base = config.CLONE_BASE_DIR or os.path.join(tempfile.gettempdir(), "agent_repos")
    return os.path.join(base, f"{repo_owner}_{repo_name}")


def _on_rm_error(func, path, exc_info):
    """
    Error handler for shutil.rmtree on Windows.
    Windows locks .git files as read-only — this makes them writable then deletes.
    """
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except Exception as e:
        log.warning(f"Could not delete {path}: {e}")


def cleanup_repo(repo_path: str):
    """Safely delete a cloned repo folder (Windows-safe)."""
    if os.path.exists(repo_path):
        shutil.rmtree(repo_path, onerror=_on_rm_error)
        log.info(f"Cleaned up: {repo_path}")


@retry(max_attempts=config.MAX_RETRIES, delay=config.RETRY_DELAY_SECONDS,
       exceptions=(subprocess.SubprocessError, AgentError))
def clone_repo(repo_owner: str, repo_name: str, github_token: str,
               branch: Optional[str] = None) -> str:
    """
    Clone a GitHub repo locally and return the path.

    Args:
        repo_owner    - GitHub username/org
        repo_name     - repository name
        github_token  - auth token
        branch        - optional specific branch to clone

    Returns:
        Local path to the cloned repo.

    Raises:
        AgentError if cloning fails after retries.
    """
    if not github_token:
        raise AgentError("No GitHub token provided", stage="clone")

    clone_dir = _get_clone_dir(repo_owner, repo_name)

    # Clean up any old copy first (Windows-safe)
    cleanup_repo(clone_dir)
    os.makedirs(clone_dir, exist_ok=True)

    clone_url = f"https://{github_token}@github.com/{repo_owner}/{repo_name}.git"

    # Build command
    cmd = ["git", "clone"]
    if branch:
        cmd += ["--branch", branch]
    cmd += [clone_url, clone_dir]

    log.info(f"Cloning {repo_owner}/{repo_name}" + (f" (branch: {branch})" if branch else ""))

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=config.CLONE_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        raise AgentError(f"Clone timed out after {config.CLONE_TIMEOUT_SECONDS}s", stage="clone")

    if result.returncode != 0:
        # Hide token in error messages
        safe_error = result.stderr.replace(github_token, "***")
        raise AgentError(f"Clone failed: {safe_error}", stage="clone")

    log.info(f"Cloned to: {clone_dir}")
    return clone_dir


def get_default_branch(repo_path: str) -> str:
    """
    Detect the repo's default branch (main vs master).
    Falls back to 'main' if detection fails.
    """
    try:
        result = subprocess.run(
            ["git", "-C", repo_path, "symbolic-ref", "refs/remotes/origin/HEAD"],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode == 0:
            # Output like: refs/remotes/origin/main
            return result.stdout.strip().split("/")[-1]
    except Exception as e:
        log.warning(f"Could not detect default branch: {e}")

    return "main"
