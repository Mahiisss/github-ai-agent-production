# AI DevOps Agent — Questions & Answers

A reference doc to handle tough questions from teammates, investors, or technical reviewers.

---

## 🧠 What is this, in one line?

An autonomous AI system that connects to a GitHub repo and automatically upgrades outdated dependencies and fixes bugs — opening a Pull Request for every change, never touching production directly.

---

## Product Questions

**Q: What problem does this actually solve?**
Developers spend hours every week on repetitive maintenance — updating outdated packages, fixing failing tests, debugging simple issues. This agent automates that entire loop: detect → fix → verify → PR. It's not replacing developers; it's removing the boring 80% so they can focus on real feature work.

**Q: How is this different from Dependabot / Renovate?**
Dependabot only opens PRs for dependency bumps — it doesn't fix the bugs that often come with those upgrades, and it has no understanding of your actual code. Our agent goes further: it reads the codebase, understands cross-file logic, and can fix bugs that span multiple files — not just bump a version number.

**Q: How is this different from GitHub Copilot / Cursor?**
Copilot and Cursor assist a human while they code. This agent runs autonomously, with no human in the loop, triggered by a scan or a failing test — and it ships the result as a PR on its own.

**Q: Isn't this just "Devin" but smaller?**
Conceptually similar in spirit (autonomous coding agent), but scoped specifically to DevOps maintenance — dependency hygiene and bug-fixing — rather than full feature development. Narrower scope, but more reliable for that specific job.

---

## How It Works

**Q: Walk me through what happens when a bug comes in.**
1. Scanner detects a failing test and sends repo info to our API
2. Agent clones the repo locally
3. Testing Agent runs the test suite to capture the actual failure
4. The codebase is indexed (Qdrant) so the agent can search by meaning, not just filename
5. AI diagnoses the root cause and identifies which file(s) need changes — possibly more than one
6. Agent applies the fix across all identified files together
7. Tests run again to verify
8. If passing → branch created, PR opened, done
9. If still failing → loop repeats (up to 5 times), then escalates to a human

**Q: What if the bug is in a file that's not even mentioned in the error?**
That's exactly why we built the Qdrant search layer. The error log alone often only points to the symptom (e.g. a wrong test result), not the cause. We search the whole codebase semantically — "what code relates to this failure" — so the agent can trace a bug from File A to the actual broken logic in File B.

**Q: What stops it from looping forever on a hard bug?**
A hard limit of 5 attempts. If the bug isn't fixed by then, the agent stops and returns `"status": "escalate"` with the root cause it found — handed to a human, never an infinite loop.

**Q: What if the AI's fix breaks something else?**
Every fix is verified by re-running the full test suite before any PR is opened. If tests fail after a fix attempt, that attempt is reverted and a different approach is tried. No fix is ever shipped without passing tests.

**Q: Does it ever push directly to the main branch?**
Never. Every change goes through a new branch + Pull Request. A human always has to click "merge." This was a non-negotiable design decision from day one.

---

## Reliability / "Production-Grade" Claims

**Q: What happens if the primary model API goes down?**
The system automatically falls back to a secondary model (Groq). If both fail, the specific job fails cleanly with a clear error — it does not crash the server or corrupt the repo.

**Q: What happens if GitHub or PyPI/NPM is slow or down?**
Every external call (clone, version lookup, PR creation) has automatic retry with exponential backoff. Transient failures self-heal without any code change.

**Q: Can a crash leave a half-cloned repo or broken state behind?**
No — every cloned repo is cleaned up in a `finally` block, meaning cleanup happens whether the job succeeds or fails. We also fixed a Windows-specific issue where locked `.git` files used to block cleanup.

**Q: Could the agent leak our GitHub token?**
No — tokens are never written to logs or error messages; they're explicitly stripped out before anything is logged or returned to the caller.

**Q: What if a dependency version comparison is wrong (e.g. 0.9 vs 0.10)?**
We use proper numeric version comparison, not string comparison — so `0.10` is correctly recognized as newer than `0.9` (a naive string comparison would get this backwards).

---

## The "Memory" / Learning Claim

**Q: You say it "learns" — what does that actually mean technically?**
Every successful fix is stored with a signature derived from the error's key lines (assertions, exception types). When a similar error appears again — even in a different repo — the agent retrieves that past fix and uses it as a hint during diagnosis, often resolving in fewer attempts.

**Q: Is this real machine learning?**
No — it's a structured memory/retrieval system, not model training. The underlying AI model doesn't change; what improves is the context we feed it. This is a deliberate, simpler, and more controllable design than trying to fine-tune a model.

**Q: Where is this memory stored — is it safe?**
Currently SQLite (a local file), which is gitignored. Designed to swap to PostgreSQL with no logic changes when we move to a shared/production database.

---

## Scale / Limitations (be honest about these)

**Q: Does this work on any size of codebase?**
It works well on small-to-medium repos today. Very large monorepos haven't been stress-tested yet — indexing time and AI context limits would need additional optimization (chunking strategy, selective indexing).

**Q: Does it support all languages?**
Today it's tuned for Python and Node.js (the two most common stacks for early-stage products). The architecture is language-agnostic in design, but test-runners and file-pattern detection would need to be extended for Java, Go, etc.

**Q: What's the single biggest unsolved problem right now?**
Bugs caused by architectural/design issues rather than logic errors — things like race conditions, bad system design, or issues that span the infrastructure layer rather than the code. The agent is strong at "the logic is wrong," weaker at "the design is wrong."

**Q: How fast is it?**
A simple dependency upgrade completes in under a minute. A multi-file bug fix typically takes 30–90 seconds depending on how many attempts are needed. The first request after a cold start takes longer due to loading the embedding model (we've since moved this to happen in the background at startup so it doesn't block the first real request).

---

## Integration Questions

**Q: What does the scanner team need to send us?**
A JSON payload with: repository info (name, owner, user ID), detected framework, current package versions, and ideally the test framework in use. We do not need GitHub tokens in that payload — tokens are fetched server-side using the user ID.

**Q: How do you get the GitHub token securely?**
Users authenticate once via GitHub OAuth; the token is stored server-side (by the backend team) and our agent retrieves it per-request using the user's ID. The token is never passed through the scanner JSON.

**Q: What API do other services call to use this?**
Two main endpoints:
- `POST /run-agent` — triggers a dependency upgrade pass
- `POST /fix-bug` — triggers the autonomous bug-fix loop

Plus `GET /status` for job history and stats, and `GET /health` for uptime checks.

---

## "Why Should I Trust This Was Actually Built Well?"

**Q: Were these claims actually tested, or just assumed?**
Every component was tested independently before integration:
- Real PyPI/NPM lookups verified against live registries
- Retry logic tested by deliberately injecting failures
- The bug-fix loop tested against a real two-file bug (wrong math operation + wrong starting value) — fixed and PR'd successfully
- Escalation tested by forcing 5 failed attempts — confirmed it stops and reports cleanly rather than looping forever

**Q: What's the actual proof this works, not just in theory?**
Live PRs opened and merged on real GitHub repos, including a case where the bug spanned two separate files and was fixed in a single pass.

---

## Quick Reference Card

| If asked... | Say... |
|---|---|
| "Does it touch prod?" | "Never — everything goes through a PR." |
| "What if it can't fix something?" | "It escalates to a human after 5 attempts, never loops forever." |
| "What if the AI is wrong?" | "Tests must pass before anything is merged — wrong fixes get reverted automatically." |
| "Does it get smarter over time?" | "Yes — it remembers past fixes and uses them as hints for similar future bugs." |
| "Is our token safe?" | "Tokens are never logged, never leaked, fetched fresh per request." |
