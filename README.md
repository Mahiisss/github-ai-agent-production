# AI DevOps Agent

An autonomous multi-agent service that keeps GitHub repositories healthy. It clones a repo, finds outdated dependencies, upgrades them, runs the project's own tests, scans for security issues, has an AI reviewer score the change, and, if it is safe, opens a real pull request with an AI-written description.

Built with Python and FastAPI. It is called by the TeslaLab backend, which queues scans for users.

## How it works

```
clone -> plan -> code (upgrade) -> test
                                    |
                    tests failing?  -> stop, needs human review
                                    |
                              security scan
                                    |
                                 reviewer
                                    |
        no secrets + tests not failing + risk != high ?
                    |                         |
                  YES                         NO
                    |                         |
               open pull request       needs_human_review
```

| Stage | Agent | What it does |
|---|---|---|
| Plan | `planner_agent` | Prioritises which dependencies to upgrade |
| Code | `code_agent` | Applies upgrades (AI-assisted, with a plain version-replace fallback) |
| Test | `testing_agent` | Runs the repo's own test suite |
| Security | `security_agent` | CVE scan (`pip-audit` / `npm audit`), secret detection, banned-pattern scan |
| Review | `reviewer_agent` | Scores confidence and decides approve or human review |
| Bug fix | `bug_fix_agent` | Autonomous multi-file bug-fix loop with a hard attempt limit |

### Reviewer policy

- Leaked secrets or failing tests always block the PR.
- Pre-existing CVEs in a repo lower confidence slightly and cap risk at "medium". They do not block an upgrade PR, since the upgrade did not introduce them.
- The approval threshold is set by `REVIEWER_CONFIDENCE_THRESHOLD` (default `0.4`).

## Setup

Requirements: Python 3.10+, Git. Node.js and npm are needed to scan and test Node projects.

```bash
pip install -r requirements.txt
cp .env.example .env      # then fill in your keys
python main.py
```

The server runs at `http://localhost:8001`. Interactive API docs are at `/docs`.

### Configuration

Set these in `.env` (see `.env.example` for the full list):

| Variable | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Primary AI model |
| `GROQ_API_KEY` | Fallback model if the primary fails |
| `REVIEWER_CONFIDENCE_THRESHOLD` | Auto-PR confidence gate (default `0.4`) |

Never commit `.env`. It is already in `.gitignore`.

## API

| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/run-agent` | Dependency upgrade pipeline |
| `POST` | `/fix-bug` | Autonomous bug fix (multi-file, memory-assisted) |
| `GET` | `/status` | Job history and stats |
| `GET` | `/health` | Health check |

Example `POST /run-agent` body:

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

## Project structure

```
main.py                 FastAPI endpoints and pipeline orchestration
config.py               Settings (loads .env)
agents/                 planner, code, testing, security, reviewer, bug_fix
core/
  llm_client.py         Claude primary, Groq fallback, robust JSON parsing
  repo_cloner.py        Clone repos with cleanup and retry
  version_fetcher.py    Real PyPI / npm versions (parallel lookups)
  pr_creator.py         Branch, commit, push and open the PR
  indexer.py            Qdrant semantic code search for bug tracing
database/memory.py      SQLite memory of past fixes and job history
utils/                  Logging and retry / error handling
```

## Reliability and safety

- Every stage is wrapped in error handling with safe fallbacks.
- Automatic retries with exponential backoff on network and API failures.
- Claude to Groq fallback if the primary model fails.
- GitHub tokens are never written to logs or error messages.
- Numeric version comparison (0.9 < 0.10).
- Detects `main` vs `master` automatically.
- Scanners that are not installed are skipped gracefully.
- Cloned repos are always cleaned up, even on failure.

## Deployment notes

Runs well as a `systemd` service on a small Linux VM. On a 1 GB instance, add swap, because the embedding model can exhaust memory. Install `nodejs`/`npm`, `pip-audit` and `detect-secrets` in the agent's environment so the security stage has its tools.

The GitHub token used for a scan needs the `repo` scope, or the agent cannot push branches or open PRs.

## Known limitations

- Tuned for Python and Node.js. Other languages need test-runner detection added.
- Very large monorepos are not stress-tested (indexing time, AI context limits).
- Design-level bugs such as race conditions are harder to fix than logic bugs.
- The memory store is local SQLite.
