"""
Request Adapter — normalizes incoming requests from ANY backend format
into the standard format our agent expects.

Why this exists:
  Different backends, scanners, or clients may send data in different shapes.
  Instead of rejecting them or asking everyone to change, we detect the format
  and normalize it. This makes the agent backend-agnostic.

Supported formats:
  1. Standard (our format) — { repository: { name, owner, userId }, result: { framework, packages } }
  2. Backend V1            — { repository: { repoUrl, framework }, dependencies: {...} }
  3. Minimal               — { repoUrl: "...", packages: {...} }

All get normalized to the standard format.
"""
import re
from utils.logger import get_logger

log = get_logger(__name__)


def normalize_dependency_request(raw: dict) -> dict:
    """
    Accept any reasonable input shape and return the standard format:
    {
        "repository": { "name": "...", "owner": "...", "userId": 0 },
        "result": {
            "framework": "...",
            "packages": { "pkg": "version" },
            "test_framework": "pytest"
        }
    }
    """
    # Already in standard format?
    repo = raw.get("repository", {})
    result = raw.get("result", {})

    if repo.get("name") and repo.get("owner") and result.get("packages"):
        log.info("Request format: standard")
        # Ensure defaults
        result.setdefault("framework", "Python")
        result.setdefault("test_framework", "pytest")
        result.setdefault("package_manager", "pip")
        repo.setdefault("userId", 0)
        return {"repository": repo, "result": result}

    # Backend V1 format — { repository: { repoUrl, framework }, dependencies: {...} }
    repo_url = repo.get("repoUrl", "") or raw.get("repoUrl", "")
    dependencies = raw.get("dependencies", {}) or raw.get("packages", {})
    framework = repo.get("framework", "") or raw.get("framework", "")
    language = repo.get("language", "") or raw.get("language", "")
    user_id = raw.get("userId", 0) or repo.get("userId", 0)

    if repo_url:
        name, owner = _parse_repo_url(repo_url)
        log.info(f"Request format: backend-v1 (converted {repo_url} → {owner}/{name})")

        # Detect framework from language if not set
        if not framework and language:
            framework = language

        # Extract github_token if backend included it
        github_token = raw.get("github_token", "") or repo.get("github_token", "")

        normalized = {
            "repository": {
                "name": name,
                "owner": owner,
                "userId": int(user_id) if user_id else 0,
            },
            "result": {
                "framework": framework or "Python",
                "packages": _clean_packages(dependencies),
                "test_framework": _guess_test_framework(framework, dependencies),
                "package_manager": _guess_package_manager(framework),
            },
        }
        if github_token:
            normalized["github_token"] = github_token
        return normalized

    # Couldn't parse — return as-is and let validation catch it
    log.warning("Request format: unknown — passing through as-is")
    return raw


def normalize_bugfix_request(raw: dict) -> dict:
    """
    Normalize a bug-fix request. Same idea — accept any shape.
    """
    repo = raw.get("repository", {})
    result = raw.get("result", {})
    error_logs = raw.get("error_logs", "")

    # Already standard?
    if repo.get("name") and repo.get("owner"):
        result.setdefault("framework", "Python")
        result.setdefault("test_framework", "pytest")
        result.setdefault("package_manager", "pip")
        repo.setdefault("userId", 0)
        return {"repository": repo, "result": result, "error_logs": error_logs}

    # Backend V1 format
    repo_url = repo.get("repoUrl", "") or raw.get("repoUrl", "")
    framework = repo.get("framework", "") or raw.get("framework", "")
    language = repo.get("language", "") or raw.get("language", "")
    user_id = raw.get("userId", 0) or repo.get("userId", 0)

    if repo_url:
        name, owner = _parse_repo_url(repo_url)
        if not framework and language:
            framework = language

        return {
            "repository": {
                "name": name,
                "owner": owner,
                "userId": int(user_id) if user_id else 0,
            },
            "result": {
                "framework": framework or "Python",
                "test_framework": _guess_test_framework(framework, {}),
                "package_manager": _guess_package_manager(framework),
            },
            "error_logs": error_logs,
        }

    log.warning("Bug-fix request format: unknown — passing through as-is")
    return raw


# ─── Helpers ───────────────────────────────────────────────

def _parse_repo_url(url: str) -> tuple:
    """
    Extract (name, owner) from a GitHub URL.
    Handles: https://github.com/owner/repo, https://github.com/owner/repo.git
    """
    url = url.strip().rstrip("/").replace(".git", "")
    parts = url.split("/")
    if len(parts) >= 2:
        name = parts[-1]
        owner = parts[-2]
        return name, owner
    return url, "unknown"


def _clean_packages(packages: dict) -> dict:
    """
    Clean package versions — remove ^ ~ >= prefixes, keep just the version number.
    { "express": "^4.17.1" } → { "express": "4.17.1" }
    """
    cleaned = {}
    for pkg, version in packages.items():
        if isinstance(version, str):
            # Remove common version prefixes
            clean_ver = re.sub(r'^[\^~>=<!\s]+', '', version).strip()
            cleaned[pkg] = clean_ver if clean_ver else "latest"
        else:
            cleaned[pkg] = "latest"
    return cleaned


def _guess_test_framework(framework: str, packages: dict) -> str:
    """Guess the test framework from the project framework and packages."""
    fw = (framework or "").lower()
    node_keywords = ["node", "express", "react", "next", "vue", "nest", "angular", "javascript", "typescript"]

    # Check packages for test frameworks
    if isinstance(packages, dict):
        if "jest" in packages or "@types/jest" in packages:
            return "jest"
        if "vitest" in packages:
            return "vitest"
        if "mocha" in packages:
            return "mocha"
        if "pytest" in packages:
            return "pytest"

    if any(k in fw for k in node_keywords):
        return "jest"
    return "pytest"


def _guess_package_manager(framework: str) -> str:
    """Guess the package manager from the framework."""
    fw = (framework or "").lower()
    node_keywords = ["node", "express", "react", "next", "vue", "nest", "angular", "javascript", "typescript"]
    if any(k in fw for k in node_keywords):
        return "npm"
    return "pip"