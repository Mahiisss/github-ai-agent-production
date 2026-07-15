"""
PR Creator — creates a branch, commits changes, pushes, and opens a GitHub PR.

Production features:
  - Retry on push failure
  - Token never leaked in logs/errors
  - Detects default branch (main/master)
  - Handles "no changes" gracefully
  - Clean PR descriptions
"""
import subprocess
import requests

from config import config
from utils.logger import get_logger
from utils.error_handler import retry, AgentError
from core.repo_cloner import get_default_branch

log = get_logger(__name__)


def _run_git(repo_path: str, *args, token: str = "") -> subprocess.CompletedProcess:
    """Run a git command, hiding the token in any error output."""
    cmd = ["git", "-C", repo_path] + list(args)
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if result.returncode != 0 and token:
        result.stderr = result.stderr.replace(token, "***")
    return result


def _has_changes(repo_path: str) -> bool:
    """Check if there are any changes to commit."""
    result = subprocess.run(
        ["git", "-C", repo_path, "status", "--porcelain"],
        capture_output=True, text=True, timeout=30,
    )
    return bool(result.stdout.strip())


@retry(max_attempts=2, delay=2.0, exceptions=(AgentError,))
def create_pr(repo_path: str, repo_owner: str, repo_name: str, github_token: str,
              title: str, body: str, changes_summary: list,
              branch_name: str = "auto/update", skip_commit: bool = False) -> dict:
    """
    Create a branch, commit all changes, push, and open a PR.

    Args:
        repo_path       - local cloned repo
        repo_owner      - GitHub owner
        repo_name       - repo name
        github_token    - auth token
        title           - PR title
        body            - PR description (markdown)
        changes_summary - list of change descriptions (for logging)
        branch_name     - name for the new branch
        skip_commit     - True when changes are ALREADY committed
                          (e.g. a git revert) — only branch + push + PR

    Returns:
        { "success": True, "pr_url": "...", "branch": "..." }
        { "success": False, "error": "..." }
    """
    if not github_token:
        raise AgentError("No GitHub token provided", stage="pr")

    # Check there's actually something to commit (unless already committed)
    if not skip_commit and not _has_changes(repo_path):
        log.warning("No changes to commit — skipping PR")
        return {"success": False, "error": "No changes to commit"}

    # Detect base branch (main vs master)
    base_branch = get_default_branch(repo_path)
    log.info(f"Base branch: {base_branch}")

    # Git operations
    if skip_commit:
        # Change is already committed (e.g. git revert) — move it to a new
        # branch: create branch at current HEAD, push it.
        steps = [
            (["checkout", "-b", branch_name], "create branch"),
            (["push", "origin", branch_name], "push"),
        ]
    else:
        steps = [
            (["checkout", "-b", branch_name], "create branch"),
            (["add", "."], "stage changes"),
            (["commit", "-m", title], "commit"),
            (["push", "origin", branch_name], "push"),
        ]

    for args, label in steps:
        result = _run_git(repo_path, *args, token=github_token)
        if result.returncode != 0:
            raise AgentError(f"Git {label} failed: {result.stderr}", stage="pr")
        log.info(f"✓ {label}")

    # Open PR via GitHub API
    pr_url = _open_pr_api(repo_owner, repo_name, github_token,
                          title, body, branch_name, base_branch)

    return {"success": True, "pr_url": pr_url, "branch": branch_name}


@retry(max_attempts=config.MAX_RETRIES, delay=2.0,
       exceptions=(requests.RequestException,))
def _open_pr_api(repo_owner: str, repo_name: str, github_token: str,
                 title: str, body: str, head_branch: str, base_branch: str) -> str:
    """Call GitHub API to open the PR. Returns the PR URL."""
    headers = {
        "Authorization": f"Bearer {github_token}",
        "Accept": "application/vnd.github+json",
    }
    payload = {
        "title": title,
        "body": body,
        "head": head_branch,
        "base": base_branch,
    }

    resp = requests.post(
        f"https://api.github.com/repos/{repo_owner}/{repo_name}/pulls",
        headers=headers, json=payload, timeout=30,
    )

    if resp.status_code == 201:
        pr_url = resp.json().get("html_url", "")
        log.info(f"PR created: {pr_url}")
        return pr_url

    # PR creation failed — give a clean error
    error_msg = resp.json().get("message", "Unknown error")
    raise AgentError(f"GitHub PR creation failed ({resp.status_code}): {error_msg}", stage="pr")


# ─── PR body builders ──────────────────────────────────────
def build_dependency_pr_body(changes: list) -> str:
    """Build a PR description for dependency upgrades."""
    body = "## 🤖 Automated Dependency Upgrade\n\n"
    body += "This PR was automatically generated by the AI agent.\n\n"
    body += "### Changes\n"
    for c in changes:
        old = c.get("current_version", c.get("old_version", ""))
        new = c.get("latest_version", "latest")
        body += f"- `{c['package']}`: `{old}` → `{new}`\n"
    body += "\n### Checklist\n- [ ] Tests passing\n- [ ] Review changes\n- [ ] Approve and merge"
    return body


def build_bugfix_pr_body(files_changed: list, root_cause: str = "") -> str:
    """Build a PR description for bug fixes."""
    body = "## 🤖 Automated Bug Fix\n\n"
    body += "This PR was automatically generated by the AI agent.\n\n"
    if root_cause:
        body += f"### Root Cause\n{root_cause}\n\n"
    body += "### Files Changed\n"
    for f in files_changed:
        body += f"- `{f}`\n"
    body += "\n### Checklist\n- [ ] Review changes\n- [ ] Tests passing\n- [ ] Approve and merge"
    return body
