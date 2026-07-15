
"""
Main API — the entry point that connects everything.

Endpoints:
  POST /run-agent   -> dependency upgrade pipeline
  POST /fix-bug     -> autonomous bug fix pipeline
  POST /rollback    -> create a revert PR for a bad change
  GET  /status      -> recent jobs and stats dashboard
  GET  /metrics     -> uptime, AI cost, active repos, environment
  GET  /health      -> health check (no auth)

Pipeline order (run-agent & fix-bug):
  lock repo -> clone -> plan -> code -> test -> security -> review -> PR (if approved)

Production layers:
  - API-key auth (X-API-Key header) — required in production env
  - Rate limiting per client
  - Per-repo concurrency lock (no two jobs on the same repo)
  - AI cost tracking
  - Rotating file logs
"""
import time

import requests
from fastapi import FastAPI, HTTPException, Request, Depends
from pydantic import BaseModel, field_validator

from config import config
from utils.logger import get_logger
from utils.error_handler import AgentError
from utils.rate_limiter import check_rate_limit
from utils.repo_lock import repo_lock, RepoBusyError, get_active_repos

from core.repo_cloner import clone_repo, cleanup_repo
from core.pr_creator import create_pr, build_dependency_pr_body, build_bugfix_pr_body
from core.rollback_manager import rollback_commit
from core.llm_client import get_cost_stats
from core.request_adapter import normalize_dependency_request, normalize_bugfix_request
from agents.planner_agent import run_planner
from agents.code_agent import run_code_agent
from agents.testing_agent import run_testing_agent
from agents.bug_fix_agent import run_bug_fix_agent
from agents.security_agent import run_security_agent
from agents.reviewer_agent import run_reviewer_agent
from database.memory import init_memory, log_job, get_recent_jobs, get_stats

log = get_logger(__name__)

app = FastAPI(title="AI DevOps Agent", version="2.0")

_started_at = time.time()


# ─── Security: API key + rate limit (dependency) ───────────
def verify_request(request: Request):
    """
    Runs before every protected endpoint:
      1. API key check (X-API-Key header)
      2. Rate limit check
    In development with no AGENT_API_KEY set, auth is skipped (rate limit still applies).
    """
    client_key = request.headers.get("X-API-Key", "")

    # ── Auth ──
    if config.AGENT_API_KEY:
        if client_key != config.AGENT_API_KEY:
            log.warning("Rejected request with missing/invalid API key")
            raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key header")
    elif config.IS_PRODUCTION:
        # Production without a key configured = server misconfigured; refuse.
        raise HTTPException(status_code=503,
                            detail="Server missing AGENT_API_KEY in production")

    # ── Rate limit (per API key, or per client IP if no key) ──
    limiter_id = client_key or (request.client.host if request.client else "unknown")
    allowed, remaining, retry_after = check_rate_limit(limiter_id)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"Rate limit exceeded. Retry after {retry_after} seconds.",
            headers={"Retry-After": str(retry_after)},
        )


# ─── Request Models ────────────────────────────────────────
class Repository(BaseModel):
    name: str
    owner: str
    userId: int

    @field_validator("name", "owner")
    @classmethod
    def not_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("must not be empty")
        return v.strip()

    @field_validator("userId")
    @classmethod
    def positive_id(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("userId must be a positive integer")
        return v


class DependencyRequest(BaseModel):
    repository: Repository
    result: dict


class BugFixRequest(BaseModel):
    repository: Repository
    result: dict
    error_logs: str = ""


class RollbackRequest(BaseModel):
    repository: Repository
    commit_sha: str = ""     # empty = revert latest commit on default branch
    reason: str = ""


# ─── Open endpoints (no auth) ──────────────────────────────
@app.get("/health")
def health():
    return {"status": "ok", "service": "ai-devops-agent",
            "environment": config.ENVIRONMENT}


# ─── Protected endpoints ───────────────────────────────────
@app.get("/status", dependencies=[Depends(verify_request)])
def status():
    """Recent jobs and stats — dashboard data."""
    return {
        "stats": get_stats(),
        "recent_jobs": get_recent_jobs(limit=20),
    }


@app.get("/metrics", dependencies=[Depends(verify_request)])
def metrics():
    """Operational metrics — uptime, AI cost, active repos."""
    return {
        "environment": config.ENVIRONMENT,
        "uptime_seconds": int(time.time() - _started_at),
        "active_repos": get_active_repos(),
        "ai_usage": get_cost_stats(),
        "jobs": get_stats(),
        "rate_limit": {
            "requests": config.RATE_LIMIT_REQUESTS,
            "window_seconds": config.RATE_LIMIT_WINDOW_SECONDS,
        },
    }


@app.post("/run-agent", dependencies=[Depends(verify_request)])
def run_agent(request_body: dict):
    """
    Dependency upgrade pipeline.
    Accepts multiple JSON formats — automatically normalized by the adapter.
    """
    # Normalize whatever format the backend sends
    data = normalize_dependency_request(request_body)

    repo = data.get("repository", {})
    result = data.get("result", {})
    repo_name = repo.get("name", "")
    repo_owner = repo.get("owner", "")
    user_id = repo.get("userId", 0)

    if not repo_name or not repo_owner:
        raise HTTPException(status_code=422, detail="Could not determine repo name/owner from request")

    framework = str(result.get("framework", "Python"))
    packages = result.get("packages", {})
    test_framework = str(result.get("test_framework", "pytest"))
    package_manager = str(result.get("package_manager", "pip"))
    github_token = data.get("github_token", "")

    try:
        with repo_lock(repo_owner, repo_name):
            return _run_dependency_pipeline(
                repo_name, repo_owner, user_id,
                framework, packages, test_framework, package_manager,
                github_token
            )
    except RepoBusyError as e:
        raise HTTPException(status_code=409, detail=str(e))


def _run_dependency_pipeline(repo_name, repo_owner, user_id,
                             framework, packages, test_framework, package_manager,
                             github_token=""):
    repo_path = None
    try:
        token = _get_token(user_id, github_token)
        repo_path = clone_repo(repo_owner, repo_name, token)

        plan = run_planner(framework, packages, test_framework)
        tasks = plan.get("tasks", [])
        if not tasks:
            return {"status": "success", "message": "All packages up to date!"}

        changes = []
        changes_summary = []
        for task in tasks:
            try:
                result = run_code_agent(task, repo_path)
                changes.append(result)
                changes_summary.append(
                    f"{result['package']} {result['old_version']} to {result['latest_version']}"
                )
            except AgentError as e:
                log.warning(f"Skipping {task.get('package')}: {e}")

        if not changes:
            return {"status": "success", "message": "No changes could be applied"}

        test_result = run_testing_agent(repo_path, framework, test_framework)

        if test_result["status"] == "fail":
            log_job(f"{repo_owner}/{repo_name}", "dependency_upgrade", "tests_failed",
                    "Upgrade broke tests", "")
            return {
                "status": "tests_failed",
                "message": "Upgrade broke tests — needs review",
                "packages_attempted": [c["package"] for c in changes],
                "test_results": _clean_test(test_result),
            }

        security_result = run_security_agent(repo_path, framework, package_manager)

        review_result = run_reviewer_agent(
            changes_summary=changes_summary,
            test_result=test_result,
            security_result=security_result,
            repo_path=repo_path,
        )

        if not review_result["approved"]:
            log_job(f"{repo_owner}/{repo_name}", "dependency_upgrade", "needs_human_review",
                    f"Reviewer blocked: {review_result['reasoning']}", "")
            return {
                "status": "needs_human_review",
                "message": "Reviewer flagged this for manual inspection before merging",
                "packages_attempted": [c["package"] for c in changes],
                "test_results": _clean_test(test_result),
                "security": _clean_security(security_result),
                "review": _clean_review(review_result),
            }

        body = build_dependency_pr_body(changes)
        body += _review_section(review_result, security_result)

        packages_str = "-".join(c["package"] for c in changes)
        pr = create_pr(
            repo_path, repo_owner, repo_name, token,
            title="chore: upgrade dependencies",
            body=body,
            changes_summary=[c["package"] for c in changes],
            branch_name=f"auto/upgrade-{packages_str}"[:60],
        )

        log_job(f"{repo_owner}/{repo_name}", "dependency_upgrade", "success",
                f"upgraded {', '.join(c['package'] for c in changes)}",
                pr.get("pr_url", ""))

        return {
            "status": "success",
            "packages_upgraded": [c["package"] for c in changes],
            "test_results": _clean_test(test_result),
            "security": _clean_security(security_result),
            "review": _clean_review(review_result),
            "pr_url": pr.get("pr_url"),
        }

    except AgentError as e:
        log.error(f"Agent error: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        log.error(f"Unexpected error: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if repo_path:
            cleanup_repo(repo_path)


@app.post("/fix-bug", dependencies=[Depends(verify_request)])
def fix_bug(request_body: dict):
    """
    Autonomous bug-fix pipeline.
    Accepts multiple JSON formats — automatically normalized by the adapter.
    """
    data = normalize_bugfix_request(request_body)

    repo = data.get("repository", {})
    result = data.get("result", {})
    repo_name = repo.get("name", "")
    repo_owner = repo.get("owner", "")
    user_id = repo.get("userId", 0)
    error_logs = data.get("error_logs", "")

    if not repo_name or not repo_owner:
        raise HTTPException(status_code=422, detail="Could not determine repo name/owner from request")

    framework = str(result.get("framework", "Python"))
    test_framework = str(result.get("test_framework", "pytest"))
    package_manager = str(result.get("package_manager", "pip"))
    github_token = data.get("github_token", "")

    try:
        with repo_lock(repo_owner, repo_name):
            return _run_bugfix_pipeline(
                repo_name, repo_owner, user_id,
                framework, test_framework, package_manager, error_logs,
                github_token
            )
    except RepoBusyError as e:
        raise HTTPException(status_code=409, detail=str(e))


def _run_bugfix_pipeline(repo_name, repo_owner, user_id,
                         framework, test_framework, package_manager, error_logs,
                         github_token=""):
    repo_path = None
    try:
        token = _get_token(user_id, github_token)
        repo_path = clone_repo(repo_owner, repo_name, token)

        repo_full = f"{repo_owner}/{repo_name}"
        result = run_bug_fix_agent(repo_path, framework, test_framework,
                                   error_logs, repo=repo_full)

        if result["status"] != "fixed" or not result.get("files_changed"):
            if "final_test_result" in result:
                result["final_test_result"] = _clean_test(result["final_test_result"])
            log_job(repo_full, "bug_fix", result.get("status", "unknown"),
                    result.get("root_cause", ""), "")
            return result

        security_result = run_security_agent(repo_path, framework, package_manager)

        changes_summary = [f"Bug fix in: {f}" for f in result["files_changed"]]
        changes_summary.append(f"Root cause: {result.get('root_cause', 'unknown')}")

        review_result = run_reviewer_agent(
            changes_summary=changes_summary,
            test_result=result.get("final_test_result", {}),
            security_result=security_result,
            repo_path=repo_path,
        )

        if not review_result["approved"]:
            log_job(repo_full, "bug_fix", "needs_human_review",
                    f"Reviewer blocked: {review_result['reasoning']}", "")
            if "final_test_result" in result:
                result["final_test_result"] = _clean_test(result["final_test_result"])
            result["security"] = _clean_security(security_result)
            result["review"]   = _clean_review(review_result)
            result["status"]   = "needs_human_review"
            result["message"]  = "Reviewer flagged this for manual inspection"
            return result

        body = build_bugfix_pr_body(result["files_changed"], result.get("root_cause", ""))
        body += _review_section(review_result, security_result)

        pr = create_pr(
            repo_path, repo_owner, repo_name, token,
            title="fix: automated bug fix",
            body=body,
            changes_summary=result["files_changed"],
            branch_name="auto/bug-fix",
        )
        result["pr_url"] = pr.get("pr_url")

        if "final_test_result" in result:
            result["final_test_result"] = _clean_test(result["final_test_result"])

        result["security"] = _clean_security(security_result)
        result["review"]   = _clean_review(review_result)

        log_job(repo_full, "bug_fix", result.get("status", "unknown"),
                result.get("root_cause", ""), result.get("pr_url", ""))

        return result

    except AgentError as e:
        log.error(f"Agent error: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        log.error(f"Unexpected error: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if repo_path:
            cleanup_repo(repo_path)


@app.post("/rollback", dependencies=[Depends(verify_request)])
def rollback(data: RollbackRequest):
    """
    Create a revert PR for a bad change.
    Empty commit_sha = revert the latest commit on the default branch.
    """
    repo_name = data.repository.name
    repo_owner = data.repository.owner
    user_id = data.repository.userId
    try:
        with repo_lock(repo_owner, repo_name):
            token = _get_token(user_id, "")
            result = rollback_commit(
                repo_owner, repo_name, token,
                commit_sha=data.commit_sha,
                reason=data.reason,
            )
            log_job(f"{repo_owner}/{repo_name}", "rollback",
                    result.get("status", "unknown"),
                    f"reverted {result.get('reverted_commit', '')[:8]}: {data.reason}",
                    result.get("pr_url", ""))
            return result
    except RepoBusyError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except AgentError as e:
        log.error(f"Rollback error: {e}")
        raise HTTPException(status_code=400, detail=str(e))


# ─── Helpers ───────────────────────────────────────────────
def _clean_test(test_result: dict) -> dict:
    if not test_result:
        return {}
    return {
        "status":  test_result.get("status"),
        "total":   test_result.get("total", 0),
        "passed":  test_result.get("passed", 0),
        "failed":  test_result.get("failed", 0),
    }


def _clean_security(security_result: dict) -> dict:
    if not security_result:
        return {}
    return {
        "risk":          security_result.get("risk"),
        "approved":      security_result.get("approved"),
        "cve_count":     security_result.get("cve_count", 0),
        "secret_count":  security_result.get("secret_count", 0),
        "pattern_count": security_result.get("pattern_count", 0),
        "summary":       security_result.get("summary"),
    }


def _clean_review(review_result: dict) -> dict:
    if not review_result:
        return {}
    return {
        "approved":   review_result.get("approved"),
        "confidence": review_result.get("confidence"),
        "risk":       review_result.get("risk"),
        "reasoning":  review_result.get("reasoning"),
        "action":     review_result.get("action"),
    }


def _review_section(review_result: dict, security_result: dict) -> str:
    conf = review_result.get("confidence", 0)
    risk = review_result.get("risk", "unknown")
    reasoning = review_result.get("reasoning", "")
    sec_summary = security_result.get("summary", "")

    return (
        f"\n\n---\n"
        f"## AI Review\n"
        f"- Confidence: {conf:.0%}\n"
        f"- Risk: {risk}\n"
        f"- Reasoning: {reasoning}\n"
        f"- Security: {sec_summary}\n"
    )


def _get_token(user_id: int, token_from_request: str = "") -> str:
    """
    Get the GitHub token — tries multiple sources in order:
      1. Token passed directly in the request payload (most flexible)
      2. GITHUB_TOKEN from .env (local testing)
      3. Fetch from backend API using userId (production)

    This 3-layer approach means:
      - Backend can include token in payload → works immediately
      - Backend doesn't have token endpoint yet → .env fallback works
      - Production with token endpoint → also works
    """
    # Source 1: token came directly in the request
    if token_from_request:
        log.info("Token source: request payload")
        return token_from_request

    # Source 2: local .env file (for testing)
    if config.GITHUB_TOKEN:
        log.info("Token source: GITHUB_TOKEN env var")
        return config.GITHUB_TOKEN

    # Source 3: fetch from backend API
    if user_id and config.TOKEN_BACKEND_URL:
        try:
            resp = requests.get(
                f"{config.TOKEN_BACKEND_URL}/api/users/{user_id}/token",
                timeout=10,
            )
            if resp.status_code == 200:
                token = resp.json().get("github_token")
                if token:
                    log.info("Token source: backend API")
                    return token
        except requests.RequestException as e:
            log.warning(f"Could not reach token backend: {e}")

    raise AgentError(
        f"No GitHub token available for user {user_id}. "
        f"Provide it via: request payload 'github_token' field, "
        f"GITHUB_TOKEN env var, or token backend endpoint.",
        stage="token"
    )


# ─── Startup ───────────────────────────────────────────────
@app.on_event("startup")
def startup():
    log.info(f"AI DevOps Agent starting up... (environment: {config.ENVIRONMENT})")
    init_memory()
    try:
        config.validate()
        log.info("Config validated — ready to serve")
    except ValueError as e:
        if config.IS_PRODUCTION:
            # In production, config problems are fatal — do not run insecurely
            log.error(f"FATAL config error in production: {e}")
            raise
        log.warning(f"Config warning: {e}")

    if config.AGENT_API_KEY:
        log.info("API-key auth: ENABLED")
    else:
        log.warning("API-key auth: DISABLED (set AGENT_API_KEY to protect the API)")

    # Pre-load the embedding model in the background so the FIRST
    # /fix-bug request doesn't wait for it to download/load.
    import threading

    def _preload():
        try:
            from core.indexer import _get_model
            _get_model()
            log.info("Embedding model pre-loaded — ready for fast indexing")
        except Exception as e:
            log.warning(f"Could not pre-load embedding model: {e}")

    threading.Thread(target=_preload, daemon=True).start()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=config.HOST, port=config.PORT)