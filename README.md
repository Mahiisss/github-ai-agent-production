# AI DevOps Agent

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![Qdrant](https://img.shields.io/badge/Qdrant-vector%20search-DC244C)
![AWS EC2](https://img.shields.io/badge/AWS-EC2-FF9900?logo=amazonaws&logoColor=white)

An autonomous multi-agent service that keeps GitHub repositories up to date and secure. Give it a repository and it clones the code, upgrades outdated dependencies, runs the project's own tests, scans for security problems, scores the change, and opens a pull request only when the change is safe.

**Verified on a real repository:** a single run upgraded 19 dependencies and opened a ready-to-review pull request with a change summary and a review report.

---

## Contents

- [Features](#features)
- [Tech stack](#tech-stack)
- [How it works](#how-it-works)
- [Quick start](#quick-start)
- [Configuration](#configuration)
- [API reference](#api-reference)
- [Project structure](#project-structure)
- [Reliability and security](#reliability-and-security)
- [Deployment](#deployment)
- [Known limitations](#known-limitations)

---

## Features

| | |
|---|---|
| **Dependency upgrades** | Python (`requirements.txt`) and Node.js (`package.json`), using real latest versions from PyPI and npm |
| **Test verification** | Runs the repository's own test suite before proposing anything |
| **Security scanning** | CVE audit, leaked-secret detection and banned-pattern checks on every change |
| **Review gate** | Confidence scoring, with hard blocks on leaked secrets and failing tests |
| **Real pull requests** | Creates a branch, commits, pushes and opens a PR with a change summary |
| **Bug-fix mode** | Multi-file fixes using semantic code search and a memory of past fixes |
| **Rollback** | Opens a revert PR for any bad commit |
| **Observability** | Job history, uptime, per-request model cost tracking and rate-limit stats |

---

## Tech stack

This agent is one of three services in the TeslaLab platform.

| Layer | Technologies |
|---|---|
| **Agent (this repo)** | Python, FastAPI, Uvicorn, Pydantic, Requests |
| **Language models** | Hosted LLM APIs with automatic primary-to-fallback switching |
| **Code search** | Qdrant vector database, Sentence-Transformers (`all-MiniLM-L6-v2`) embeddings |
| **Memory and job history** | SQLite by default, PostgreSQL in production |
| **Security tooling** | `pip-audit`, `npm audit`, `detect-secrets`, custom regex pattern scanner |
| **Integrations** | GitHub REST API, PyPI and npm registries |
| **Backend service** | Node.js, Express, Prisma ORM, PostgreSQL (Supabase), BullMQ, Redis, JWT, GitHub OAuth (Passport), Brevo email |
| **Frontend service** | React, Vite, Tailwind CSS, Axios |
| **Infrastructure** | AWS EC2 with `systemd` (agent), AWS Amplify (frontend), Render (backend and Redis), Supabase (database) |

### Platform architecture

```
  React dashboard (Amplify)
          |
          v
  Node/Express API (Render) ---> PostgreSQL (Supabase)
          |
          v
  BullMQ job queue (Redis)
          |
          v
  AI DevOps Agent (EC2, this repo) ---> GitHub API (branch, commit, PR)
```

---

## How it works

```
clone -> plan -> upgrade -> test
                             |
         tests failing? -----+--> stop: needs human review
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

| Stage | Module | Responsibility |
|---|---|---|
| Plan | `agents/planner_agent.py` | Chooses and prioritises the dependencies to upgrade |
| Upgrade | `agents/code_agent.py` | Edits manifest files, with a plain version-replace fallback |
| Test | `agents/testing_agent.py` | Runs the repository's own tests with a timeout |
| Security | `agents/security_agent.py` | CVE audit, secret detection and banned-pattern scan |
| Review | `agents/reviewer_agent.py` | Scores confidence and decides auto-PR or human review |
| Bug fix | `agents/bug_fix_agent.py` | Multi-file fix loop, capped at 5 attempts |

### Review policy

- Leaked secrets or failing tests **always** block the pull request.
- CVEs that already exist in the repository lower confidence slightly and cap risk at "medium". They do not block an upgrade, because the upgrade did not introduce them and often fixes them.
- The approval threshold is configurable with `REVIEWER_CONFIDENCE_THRESHOLD` (default `0.4`).

---

## Quick start

**Requirements:** Python 3.10+ and Git. Node.js and npm are needed to scan and test Node projects.

```bash
git clone https://github.com/Mahiisss/github-ai-agent-production.git
cd github-ai-agent-production

python -m venv venv
source venv/bin/activate            # Windows: venv\Scripts\activate

pip install -r requirements.txt
pip install pip-audit detect-secrets   # optional, enables the full security scan

cp .env.example .env                # then fill in your keys
python main.py
```

The server starts on `http://localhost:8001`. Interactive API docs are at `http://localhost:8001/docs`.

---

## Configuration

All settings are read from `.env` or environment variables. See `.env.example` for the template.

| Variable | Default | Purpose |
|---|---|---|
| `ENVIRONMENT` | `development` | `production` enables strict config checks |
| `AGENT_API_KEY` | none | Required `X-API-Key` header value (mandatory in production) |
| `ANTHROPIC_API_KEY` | none | Primary model API key |
| `GROQ_API_KEY` | none | Fallback model API key |
| `REVIEWER_CONFIDENCE_THRESHOLD` | `0.4` | Minimum confidence for an automatic PR |
| `RATE_LIMIT_REQUESTS` | `30` | Requests allowed per window |
| `RATE_LIMIT_WINDOW_SECONDS` | `60` | Rate-limit window length |
| `TOKEN_BACKEND_URL` | `http://localhost:8000` | Backend used to fetch each user's GitHub token |
| `GITHUB_TOKEN` | none | Local testing only |
| `DATABASE_URL` | empty (SQLite) | PostgreSQL connection string for production |
| `QDRANT_URL` | `:memory:` | Qdrant server URL |
| `QDRANT_API_KEY` | none | Qdrant API key |
| `LOG_TO_FILE` / `LOG_DIR` | `true` / `logs` | Rotating file logs |

At least one model key is required. `.env` is git-ignored. Never commit it.

---

## API reference

All endpoints except `/health` require the `X-API-Key` header when `AGENT_API_KEY` is set.

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/health` | Health check (no auth) |
| `POST` | `/run-agent` | Run the dependency-upgrade pipeline |
| `POST` | `/fix-bug` | Autonomous multi-file bug fix |
| `POST` | `/rollback` | Open a revert PR for a commit (latest commit if none is given) |
| `GET` | `/status` | Recent jobs and statistics |
| `GET` | `/metrics` | Uptime, model cost, active repositories and rate limits |

### Example: run the upgrade pipeline

```bash
curl -X POST http://localhost:8001/run-agent \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-agent-api-key>" \
  -d '{
    "repository": { "name": "my-repo", "owner": "my-user", "userId": 123 },
    "result": {
      "framework": "Python",
      "packages": { "fastapi": "0.89" },
      "test_framework": "pytest"
    }
  }'
```

### Example: roll back a change

```bash
curl -X POST http://localhost:8001/rollback \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-agent-api-key>" \
  -d '{
    "repository": { "name": "my-repo", "owner": "my-user", "userId": 123 },
    "commit_sha": "",
    "reason": "upgrade broke the build"
  }'
```

| Status | Meaning |
|---|---|
| `401` | Missing or invalid `X-API-Key` |
| `409` | Another job is already running on this repository |
| `429` | Rate limit exceeded (see the `Retry-After` header) |

---

## Project structure

```
main.py                  FastAPI app, auth, rate limiting, pipeline orchestration
config.py                Settings, loaded from .env, with production validation
agents/
  planner_agent.py       Chooses which dependencies to upgrade
  code_agent.py          Applies the upgrades
  testing_agent.py       Runs the repository's tests
  security_agent.py      CVE, secret and pattern scanning
  reviewer_agent.py      Confidence scoring and the PR gate
  bug_fix_agent.py       Multi-file bug-fix loop
core/
  llm_client.py          Model client with automatic fallback and JSON parsing
  repo_cloner.py         Clone with retry and guaranteed cleanup
  version_fetcher.py     Latest PyPI / npm versions, looked up in parallel
  pr_creator.py          Branch, commit, push and open the pull request
  rollback_manager.py    Revert pull requests for bad commits
  request_adapter.py     Normalises requests from different backend formats
  indexer.py             Qdrant semantic code search
database/
  memory.py              Past fixes and job history (SQLite or PostgreSQL)
utils/
  logger.py              Rotating file and console logging
  error_handler.py       Retry decorator and safe execution helpers
  rate_limiter.py        Per-key / per-IP rate limiting
  repo_lock.py           Per-repository job locking
```

---

## Reliability and security

**Reliability**
- Every stage has error handling with a safe fallback, so one failure never crashes the server.
- Automatic retries with backoff on network and API errors.
- Automatic switch to the fallback model if the primary model fails.
- Per-repository locking, so two jobs never edit the same repository at once.
- Numeric version comparison (`0.9 < 0.10`) and automatic `main` / `master` detection.
- Missing scanner tools are skipped instead of failing the run.
- Cloned repositories are always cleaned up, even when a run fails.

**Security**
- API-key authentication on every protected endpoint, required in production.
- Per-key or per-IP rate limiting.
- Each user's GitHub token is fetched from the backend at run time and never written to logs or error messages.
- Leaked secrets in a change block the pull request.
- Strict config validation refuses to start in production without the required keys.

---

## Deployment

The agent runs as a `systemd` service on a small Linux VM (AWS EC2).

```ini
# /etc/systemd/system/ai-agent.service
[Unit]
Description=AI DevOps Agent
After=network.target

[Service]
User=ubuntu
WorkingDirectory=/home/ubuntu/github-ai-agent-production
EnvironmentFile=/home/ubuntu/github-ai-agent-production/.env
ExecStart=/home/ubuntu/github-ai-agent-production/venv/bin/python main.py
Restart=always

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now ai-agent.service
sudo journalctl -u ai-agent.service -f       # follow logs
```

**Notes**
- On a 1 GB instance, add swap. The embedding model can run out of memory without it.
- Install `nodejs`, `npm`, `pip-audit` and `detect-secrets` on the server so the security stage has its tools.
- The GitHub token used for a scan needs the `repo` scope. Without it the agent cannot push branches or open pull requests.
- Set `ENVIRONMENT=production`, `AGENT_API_KEY` and `DATABASE_URL` in production.

---

## Known limitations

- Tuned for Python and Node.js. Other languages need test-runner detection added.
- Very large monorepos have not been stress-tested (indexing time, context limits).
- Design-level bugs such as race conditions are harder to fix automatically than logic bugs.
- Without `DATABASE_URL`, memory is stored in local SQLite and suits a single instance only.
