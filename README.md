# AI DevOps Agent

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)

An autonomous multi-agent service that keeps GitHub repositories up to date. Point it at a repo and it clones the code, upgrades outdated dependencies, runs the project's own tests, scans for security problems, scores the change, and opens a pull request when the change is safe.

It was verified end to end on a real repository: one run upgraded 19 dependencies and opened a ready-to-review PR with a generated description and a review summary.

## Features

- **Dependency upgrades** for Python (`requirements.txt`) and Node.js (`package.json`), using real versions from PyPI and npm
- **Runs the repo's own tests** before anything is proposed
- **Security scan**: CVE audit, leaked-secret detection and banned-pattern checks
- **Review gate** that blocks on leaked secrets or failing tests
- **Opens a real pull request** with a description of what changed and why
- **Bug-fix mode**: multi-file fixes with semantic code search and a memory of past fixes
- **Resilient by design**: retries, model fallback, safe cleanup, tokens never logged

## How it works

```
clone -> plan -> upgrade -> test
                             |
         tests failing? -----+--> stop, needs human review
                             |
                       security scan
                             |
                          reviewer
                             |
     no secrets, tests not failing, risk not high?
                |                        |
               yes                       no
                |                        |
        open pull request        needs_human_review
```

| Stage | Module | What it does |
|---|---|---|
| Plan | `agents/planner_agent.py` | Decides and prioritises which dependencies to upgrade |
| Upgrade | `agents/code_agent.py` | Applies the upgrades, with a plain version-replace fallback |
| Test | `agents/testing_agent.py` | Runs the repository's own test suite |
| Security | `agents/security_agent.py` | `pip-audit` / `npm audit`, secret detection, banned patterns |
| Review | `agents/reviewer_agent.py` | Confidence score and the approve / human-review decision |
| Bug fix | `agents/bug_fix_agent.py` | Multi-file fix loop with a hard attempt limit |

### Review policy

- Leaked secrets or failing tests **always** block the PR.
- CVEs already present in the repo lower confidence slightly and cap risk at "medium". They do not block an upgrade PR, because the upgrade did not introduce them and may fix them.
- The approval threshold is set by `REVIEWER_CONFIDENCE_THRESHOLD` (default `0.4`).

## Quick start

Requirements: Python 3.10+ and Git. Node.js and npm are needed to scan and test Node projects.

```bash
git clone https://github.com/Mahiisss/github-ai-agent-production.git
cd github-ai-agent-production
pip install -r requirements.txt
cp .env.example .env        # fill in your keys
python main.py
```

The server starts on `http://localhost:8001`. Interactive API docs are at `http://localhost:8001/docs`.

### Configuration

Set these in `.env` (see `.env.example` for the full list):

| Variable | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Primary model API key |
| `GROQ_API_KEY` | Fallback model API key |
| `REVIEWER_CONFIDENCE_THRESHOLD` | Auto-PR confidence gate (default `0.4`) |

At least one model key is required. `.env` is git-ignored, so never commit it.

## API

| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/run-agent` | Run the dependency-upgrade pipeline |
| `POST` | `/fix-bug` | Autonomous multi-file bug fix |
| `GET` | `/status` | Job history and statistics |
| `GET` | `/health` | Health check |

```bash
curl -X POST http://localhost:8001/run-agent \
  -H "Content-Type: application/json" \
  -d '{
    "repository": { "name": "my-repo", "owner": "my-user", "userId": 123 },
    "result": {
      "framework": "Python",
      "packages": { "fastapi": "0.89" },
      "test_framework": "pytest"
    }
  }'
```

## Project structure

```
main.py                  FastAPI endpoints and pipeline orchestration
config.py                Settings (loads .env)
agents/                  planner, code, testing, security, reviewer, bug_fix
core/
  llm_client.py          Model client with automatic fallback and JSON parsing
  repo_cloner.py         Clone repositories with cleanup and retry
  version_fetcher.py     Real PyPI / npm versions, looked up in parallel
  pr_creator.py          Branch, commit, push and open the pull request
  indexer.py             Qdrant semantic code search for bug tracing
database/memory.py       SQLite memory of past fixes and job history
utils/                   Logging, retry and error handling
```

## Reliability and safety

- Every stage has error handling and a safe fallback, so one failure never crashes a run.
- Automatic retries with exponential backoff on network and API errors.
- Automatic fallback to a second model if the primary one fails.
- GitHub tokens are never written to logs or error messages.
- Numeric version comparison (`0.9 < 0.10`) and automatic `main` / `master` detection.
- Scanners that are not installed are skipped instead of failing the run.
- Cloned repositories are always cleaned up, even when a run fails.

## Deployment

The agent runs well as a `systemd` service on a small Linux VM.

- On a 1 GB instance, add swap. The embedding model can run out of memory without it.
- Install `nodejs`, `npm`, `pip-audit` and `detect-secrets` in the agent's environment so the security stage has its tools.
- The GitHub token used for a scan needs the `repo` scope. Without it the agent cannot push branches or open pull requests.

## Known limitations

- Tuned for Python and Node.js. Other languages need test-runner detection added.
- Very large monorepos have not been stress-tested (indexing time, context limits).
- Design-level bugs such as race conditions are harder to fix than logic bugs.
- The memory store is local SQLite.
