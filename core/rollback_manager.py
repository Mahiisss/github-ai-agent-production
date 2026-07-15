"""
Rollback Manager — undo a bad automated change safely.

If an agent-created PR was merged and it turns out to be bad, this creates a
REVERT PR — it never force-pushes or rewrites history. The revert itself goes
through a PR, keeping the same safety rule as everything else:
nothing touches the main branch directly.

Flow:
  clone repo -> git revert <commit> (no-edit) -> push revert branch -> open PR

Production features:
  - Never force-pushes, never deletes branches
  - Works with merge commits (uses -m 1 automatically when needed)
  - Token never leaked in errors
  - Cleans up its clone even on failure (caller uses cleanup_repo)
"""
import subprocess

from config import config
from utils.logger import get_logger
from utils.error_handler import AgentError
from core.repo_cloner import clone_repo, cleanup_repo, get_default_branch
from core.pr_creator import create_pr

log = get_logger(__name__)


def rollback_commit(owner: str, name: str, token: str,
                    commit_sha: str = "", reason: str = "") -> dict:
    """
    Create a revert PR for a commit.

    Args:
        owner       - repo owner
        name        - repo name
        token       - GitHub token
        commit_sha  - commit to revert. Empty = latest commit on default branch.
        reason      - why we're rolling back (goes in the PR body)

    Returns:
        { "status": "success", "reverted_commit": sha, "pr_url": "..." }
    """
    repo_path = None
    try:
        repo_path = clone_repo(owner, name, token)
        branch = get_default_branch(repo_path)

        # Resolve the commit to revert
        target = commit_sha.strip() if commit_sha else _latest_commit(repo_path, branch)
        short = target[:8]
        log.info(f"Rolling back commit {short} on {owner}/{name}")

        # Is it a merge commit? (revert needs -m 1 for merges)
        is_merge = _is_merge_commit(repo_path, target)

        cmd = ["git", "-C", repo_path, "revert", "--no-edit"]
        if is_merge:
            cmd += ["-m", "1"]
        cmd.append(target)

        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if result.returncode != 0:
            err = (result.stderr or "").replace(token, "***")
            raise AgentError(f"git revert failed: {err[:300]}", stage="rollback")

        # Push the revert as a PR (create_pr makes the branch + pushes + opens PR)
        body = (
            f"## Automated Rollback\n\n"
            f"Reverts commit `{short}`.\n\n"
            f"**Reason:** {reason or 'Rollback requested'}\n\n"
            f"This revert was created by the AI DevOps Agent. "
            f"Review and merge to undo the change."
        )
        pr = create_pr(
            repo_path, owner, name, token,
            title=f"revert: rollback {short}",
            body=body,
            changes_summary=[f"revert {short}"],
            branch_name=f"auto/rollback-{short}",
            skip_commit=True,   # revert already committed the change
        )

        log.info(f"Rollback PR created: {pr.get('pr_url')}")
        return {
            "status": "success",
            "reverted_commit": target,
            "pr_url": pr.get("pr_url"),
        }

    finally:
        if repo_path:
            cleanup_repo(repo_path)


def _latest_commit(repo_path: str, branch: str) -> str:
    """Get the latest commit SHA on a branch."""
    result = subprocess.run(
        ["git", "-C", repo_path, "rev-parse", branch],
        capture_output=True, text=True, timeout=15,
    )
    if result.returncode != 0:
        raise AgentError("Could not resolve latest commit", stage="rollback")
    return result.stdout.strip()


def _is_merge_commit(repo_path: str, sha: str) -> bool:
    """True if the commit has more than one parent (i.e. a merge)."""
    result = subprocess.run(
        ["git", "-C", repo_path, "rev-list", "--parents", "-n", "1", sha],
        capture_output=True, text=True, timeout=15,
    )
    parts = (result.stdout or "").strip().split()
    return len(parts) > 2   # sha + 2+ parents = merge
