# AI DevOps Agent — Production

Autonomous agent that upgrades dependencies and fixes bugs — with security
scanning and AI-reviewed confidence scoring — then opens a PR.

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env      # then fill in your keys
```

## Run

```bash
python main.py
```

Server runs at `http://localhost:8001`
Interactive API docs: `http://localhost:8001/docs`

## Pipeline

```
clone -> plan -> code fix -> test
                              |
                  test fail? -> return early (needs review)
                              |
                        security scan
                              |
                          reviewer (confidence score)
                              |
   no secrets, tests not failing, risk != high?
        (confidence >= REVIEWER_CONFIDENCE_THRESHOLD, default 0.4)
                    |                    |
                  YES                   NO
                    |                    |
                open PR          needs_human_review
                                  (no PR opened)
```

## Endpoints

### POST /run-agent — Dependency Upgrade
```json
{
  "repository": { "name": "repo", "owner": "user", "userId": 123 },
  "result": {
    "framework": "Python",
    "packages": { "fastapi": "0.89" },
    "test_framework": "pytest"
  }
}
```

### POST /fix-bug — Autonomous Bug Fix (multi-file, memory-assisted)
```json
{
  "repository": { "name": "repo", "owner": "user", "userId": 123 },
  "result": { "framework": "Python", "test_framework": "pytest" },
  "error_logs": "optional build logs"
}
```

### GET /status — Job history + stats dashboard
### GET /health — Health check

## Structure

```
config.py              Settings + API keys (.env loaded automatically)
utils/
  logger.py            Centralized logging
  error_handler.py     Retry decorator + safe_run (never crash)
core/
  llm_client.py        Claude primary, Groq fallback, robust JSON parsing
  repo_cloner.py        Clone repos (Windows-safe cleanup, retry)
  version_fetcher.py    Real PyPI/NPM versions (parallel lookups)
  pr_creator.py          Branch + commit + push + PR
  indexer.py             Qdrant semantic code search (multi-file bug tracing)
agents/
  planner_agent.py       Decide + prioritize dependency tasks
  code_agent.py           Apply dependency upgrades (AI + fallback replace)
  testing_agent.py        Run the repo's own test suite locally
  bug_fix_agent.py        Autonomous multi-file bug-fix loop (memory-assisted)
  security_agent.py       CVE scan, secret detection, banned-pattern scan
  reviewer_agent.py       Confidence scoring + auto-approve/human-review gate
database/
  memory.py               SQLite — learns from past fixes, job history
main.py                   FastAPI endpoints, full pipeline orchestration
```

## Production features

- Never crashes — every stage wrapped in error handling with safe fallbacks
- Auto-retry on network/API failures (exponential backoff)
- Claude -> Groq fallback if the primary AI model fails
- GitHub token never leaked in logs or error messages
- Numeric version comparison (0.9 < 0.10 handled correctly)
- Auto-detects main vs master branch
- Multi-file bug fixing — Qdrant search finds the real file even when the
  error only points to a symptom in a different file
- Bug-fix loop has a hard attempt limit (never loops forever) and escalates
  cleanly to human review
- Memory layer — remembers past fixes and reuses them as hints
- Security agent gracefully skips any scanner tool that isn't installed
- Reviewer agent hard-blocks only on leaked secrets or failing tests —
  the AI is never blindly trusted
- Pre-existing CVEs in a repo cap risk at "medium" and do not block a
  dependency-upgrade PR
- Confidence threshold is configurable via the REVIEWER_CONFIDENCE_THRESHOLD
  env var (default 0.4)
- Cloned repos always cleaned up (finally block), even on failure
- Parallel dependency version lookups (fast even with many packages)

## Known limitations (honest)

- Tuned for Python and Node.js; other languages need test-runner detection added
- Very large monorepos not yet stress-tested (indexing time, AI context limits)
- Architectural/design bugs (race conditions, system-level issues) are harder
  to fix than logic bugs
- Memory store is SQLite (local file) — swap to PostgreSQL for multi-instance
  production deployments
