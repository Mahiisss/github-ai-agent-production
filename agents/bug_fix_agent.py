"""
Bug Fix Agent — the autonomous debugger.

Role: Given failing tests/logs, it loops: diagnose -> fix -> test -> repeat,
until tests pass or it hits the attempt limit (then escalates to human).

Production features:
  - Agentic loop with hard attempt limit (no infinite loops)
  - Diagnoses root cause AND picks the right file
  - Only edits files that actually exist
  - Verifies each fix by re-running tests
  - Escalates cleanly when it can't fix
  - Never crashes
"""
import os

from config import config
from utils.logger import get_logger
from utils.error_handler import AgentError
from core.llm_client import ask_ai, ask_ai_json
from core.indexer import CodeIndex
from agents.testing_agent import run_testing_agent
from database.memory import recall_similar_fix, remember_fix

log = get_logger(__name__)

SKIP_DIRS = {".git", "node_modules", "__pycache__", "venv", ".venv",
             "dist", "build", ".pytest_cache"}
CODE_EXTENSIONS = {".py", ".js", ".ts", ".jsx", ".tsx", ".java", ".go", ".rb"}

DIAGNOSE_SYSTEM = """You are a senior debugging engineer. You analyze error logs \
and identify the exact root cause and which file needs fixing. Respond only with JSON."""

FIX_SYSTEM = """You are a senior developer fixing a bug. You make the minimal change \
needed to fix the failing test, keeping everything else identical. Return only the \
corrected file content."""


def run_bug_fix_agent(repo_path: str, framework: str = "Python",
                      test_framework: str = "pytest", error_logs: str = "",
                      repo: str = "") -> dict:
    """
    Run the autonomous bug-fixing loop.

    Returns:
        {
          "status": "fixed" | "escalate" | "no_bug",
          "attempts": int,
          "files_changed": [...],
          "root_cause": "...",
          "final_test_result": {...}
        }
    """
    log.info("Bug Fix Agent starting")
    files_changed = []
    last_root_cause = ""

    # Get initial errors if not provided
    if not error_logs:
        test_result = run_testing_agent(repo_path, framework, test_framework)
        if test_result["status"] == "pass":
            log.info("Tests already pass — nothing to fix")
            return {
                "status": "no_bug",
                "attempts": 0,
                "files_changed": [],
                "root_cause": "",
                "final_test_result": test_result,
            }
        if test_result["status"] in ("no_tests", "error"):
            log.warning(f"Cannot debug — test status: {test_result['status']}")
            return {
                "status": "escalate",
                "attempts": 0,
                "files_changed": [],
                "root_cause": f"Cannot run tests: {test_result['status']}",
                "final_test_result": test_result,
            }
        error_logs = test_result["raw_output"]

    repo_files = _list_code_files(repo_path)
    if not repo_files:
        return {
            "status": "escalate",
            "attempts": 0,
            "files_changed": [],
            "root_cause": "No code files found in repo",
            "final_test_result": {},
        }

    # Check memory — have we seen a similar bug before?
    memory_hint = recall_similar_fix(error_logs, framework)
    if memory_hint:
        log.info(f"Memory: similar bug fixed before in {memory_hint['files_changed']}")

    # Build a searchable index of the codebase (helps find the RIGHT file
    # even when the bug is in a different file than the error mentions).
    # If indexing fails, we fall back to plain file-list diagnosis.
    code_index = CodeIndex().build(repo_path)

    # Agentic loop — each attempt can fix MULTIPLE files at once
    test_result = {}
    previous_attempts = []   # what we tried before (so AI learns)
    for attempt in range(1, config.MAX_BUG_FIX_ATTEMPTS + 1):
        log.info(f"Bug fix attempt {attempt}/{config.MAX_BUG_FIX_ATTEMPTS}")

        # Diagnose — may return MULTIPLE files that need fixing together
        diagnosis = _diagnose(error_logs, framework, repo_files,
                              code_index, previous_attempts, memory_hint)
        files_to_fix = diagnosis.get("files_to_fix", [])
        root_cause = diagnosis.get("root_cause", "unknown")
        last_root_cause = root_cause

        # Keep only valid files
        files_to_fix = [f for f in files_to_fix if f in repo_files]
        if not files_to_fix:
            log.warning("No valid files identified — escalating")
            return _escalate(attempt, files_changed, root_cause, test_result)

        log.info(f"Root cause: {root_cause} | Files: {', '.join(files_to_fix)}")

        # Save originals so we can revert ALL if the fix doesn't work
        originals = {}
        for fname in files_to_fix:
            fpath = os.path.join(repo_path, fname)
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    originals[fname] = f.read()
            except (FileNotFoundError, UnicodeDecodeError):
                originals[fname] = None

        # Fix all files together (AI sees them as a related set)
        applied = _apply_multi_fix(repo_path, files_to_fix, root_cause,
                                   error_logs, framework)
        if not applied:
            log.warning("Could not apply fixes this attempt")
            previous_attempts.append(f"Tried {files_to_fix} but couldn't apply")
            continue

        for fname in files_to_fix:
            if fname not in files_changed:
                files_changed.append(fname)

        # Re-test
        test_result = run_testing_agent(repo_path, framework, test_framework)

        if test_result["status"] == "pass":
            log.info(f"Bug fixed in {attempt} attempt(s)! Files: {files_changed}")
            # Save this fix to memory so we learn from it
            remember_fix(repo or repo_path, error_logs, root_cause,
                         files_changed, framework)
            return {
                "status": "fixed",
                "attempts": attempt,
                "files_changed": files_changed,
                "root_cause": root_cause,
                "final_test_result": test_result,
            }

        # Didn't work — revert ALL files and record what we tried
        for fname, content in originals.items():
            if content is not None:
                with open(os.path.join(repo_path, fname), "w", encoding="utf-8") as f:
                    f.write(content)
                if fname in files_changed:
                    files_changed.remove(fname)

        previous_attempts.append(
            f"Tried fixing {files_to_fix} (cause: {root_cause}) — tests still failed"
        )
        error_logs = test_result.get("raw_output", error_logs)
        log.info(f"Still failing ({test_result.get('failed', '?')} failed) — "
                 f"rethinking which files to fix")

    # Hit attempt limit
    log.warning(f"Could not fix after {config.MAX_BUG_FIX_ATTEMPTS} attempts — escalating")
    return _escalate(config.MAX_BUG_FIX_ATTEMPTS, files_changed, last_root_cause, test_result)


def _escalate(attempts, files_changed, root_cause, test_result) -> dict:
    return {
        "status": "escalate",
        "attempts": attempts,
        "files_changed": files_changed,
        "root_cause": root_cause,
        "final_test_result": test_result,
        "message": "Needs human review",
    }


def _diagnose(error_logs: str, framework: str, repo_files: list,
              code_index=None, previous_attempts=None, memory_hint=None) -> dict:
    """
    Ask AI for root cause + which file(s) to fix.
    Can return MULTIPLE files when a bug spans several files.
    Uses the code index to surface the most relevant code.
    """
    previous_attempts = previous_attempts or []

    # Search the codebase for code relevant to the error
    relevant_context = ""
    if code_index is not None and getattr(code_index, "available", False):
        results = code_index.search(error_logs[:500], top_k=6)
        if results:
            relevant_context = "\n\nMost relevant code (found by searching the codebase):\n"
            for r in results:
                relevant_context += (
                    f"\n--- {r['file']} (line {r['start_line']}, "
                    f"relevance {r['score']}) ---\n{r['text'][:600]}\n"
                )

    # Memory hint from a similar past fix
    memory_note = ""
    if memory_hint:
        memory_note = (
            f"\n\nA similar bug was fixed before:\n"
            f"- Past root cause: {memory_hint.get('root_cause', '')}\n"
            f"- Files that were changed: {memory_hint.get('files_changed', [])}\n"
            f"Consider whether the same files are involved here."
        )

    # Tell the AI what was already tried so it changes approach
    history_note = ""
    if previous_attempts:
        history_note = "\n\nPrevious attempts that did NOT work (try a different approach):\n"
        for a in previous_attempts:
            history_note += f"- {a}\n"

    prompt = f"""Analyze these test failure logs and identify the root cause.

Framework: {framework}

Error logs:
{error_logs[:3000]}

Files available in the repo:
{_format_files(repo_files)}
{relevant_context}
{memory_note}
{history_note}

Important guidance:
- The bug may span MULTIPLE files. If fixing one file isn't enough, identify ALL files that need changes together.
- Trace the actual cause: if function A calls function B in another file, and the logic is wrong across both, list both files.
- Example: if a total is computed by multiplying but starts at 0, both the multiply function AND the starting value need fixing.

Return ONLY this JSON:
{{
  "root_cause": "<description of what is broken and in which files>",
  "files_to_fix": ["<file1>", "<file2>"]
}}

Every file in files_to_fix MUST be from the list above. Include only files that genuinely need changes."""

    try:
        result = ask_ai_json(prompt, system=DIAGNOSE_SYSTEM)
        if "files_to_fix" not in result and "file_to_fix" in result:
            result["files_to_fix"] = [result["file_to_fix"]]
        return result
    except AgentError as e:
        log.warning(f"Diagnosis failed: {e}")
        return {}


def _apply_multi_fix(repo_path: str, files_to_fix: list, root_cause: str,
                     error_logs: str, framework: str) -> bool:
    """
    Fix multiple related files together. The AI sees ALL the files at once,
    so it can make consistent changes across them.
    Returns True if at least one file was successfully changed.
    """
    # Read all the files
    file_contents = {}
    for fname in files_to_fix:
        fpath = os.path.join(repo_path, fname)
        try:
            with open(fpath, "r", encoding="utf-8") as f:
                file_contents[fname] = f.read()
        except (FileNotFoundError, UnicodeDecodeError) as e:
            log.warning(f"Cannot read {fname}: {e}")

    if not file_contents:
        return False

    # Build a prompt showing all files together
    files_section = ""
    for fname, content in file_contents.items():
        files_section += f"\n=== FILE: {fname} ===\n{content}\n"

    prompt = f"""Fix the bug. It may require changes across MULTIPLE files.

Root cause: {root_cause}

Error logs:
{error_logs[:2000]}

Here are the files that may need fixing:
{files_section}

Fix ALL files needed to make the failing test pass. Make consistent changes across files.

Return ONLY this JSON (include every file you changed):
{{
  "files": {{
    "<filename>": "<complete corrected file content>",
    "<filename2>": "<complete corrected file content>"
  }}
}}

Return the COMPLETE content for each file, not just the changed lines."""

    try:
        result = ask_ai_json(prompt, system=FIX_SYSTEM)
    except AgentError as e:
        log.warning(f"Multi-fix generation failed: {e}")
        return False

    fixes = result.get("files", {})
    if not fixes:
        return False

    # Write each fixed file
    applied_any = False
    for fname, new_content in fixes.items():
        if fname not in files_to_fix:
            continue  # don't touch files we didn't intend to
        if not new_content or not new_content.strip():
            continue
        fpath = os.path.join(repo_path, fname)
        with open(fpath, "w", encoding="utf-8") as f:
            f.write(new_content)
        log.info(f"Applied fix to {fname}")
        applied_any = True

    return applied_any


def _apply_fix(repo_path: str, file_to_fix: str, root_cause: str,
               error_logs: str, framework: str) -> bool:
    """Ask AI to fix the file and write it. Returns True if applied."""
    full_path = os.path.join(repo_path, file_to_fix)

    try:
        with open(full_path, "r", encoding="utf-8") as f:
            current_code = f.read()
    except (FileNotFoundError, UnicodeDecodeError) as e:
        log.warning(f"Cannot read {file_to_fix}: {e}")
        return False

    prompt = f"""Fix the bug in this {framework} file.

Root cause: {root_cause}

Error logs:
{error_logs[:2000]}

Current code in {file_to_fix}:
{current_code}

Return ONLY the complete corrected file content. Fix only the bug — keep everything \
else the same."""

    try:
        fixed_code = ask_ai(prompt, system=FIX_SYSTEM)
    except AgentError as e:
        log.warning(f"Fix generation failed: {e}")
        return False

    # Strip markdown fences
    fixed_code = fixed_code.strip()
    if fixed_code.startswith("```"):
        lines = fixed_code.split("\n")
        if lines[-1].strip() == "```":
            lines = lines[1:-1]
        else:
            lines = lines[1:]
        fixed_code = "\n".join(lines)

    # Sanity check — don't write empty files
    if not fixed_code.strip():
        log.warning("AI returned empty fix — skipping")
        return False

    with open(full_path, "w", encoding="utf-8") as f:
        f.write(fixed_code)

    log.info(f"Applied fix to {file_to_fix}")
    return True


def _list_code_files(repo_path: str, max_files: int = 60) -> list:
    """List code files in the repo (skips junk folders)."""
    files = []
    for root, dirs, fnames in os.walk(repo_path):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fn in fnames:
            if os.path.splitext(fn)[1] in CODE_EXTENSIONS:
                rel = os.path.relpath(os.path.join(root, fn), repo_path)
                files.append(rel)
                if len(files) >= max_files:
                    return files
    return files


def _format_files(files: list) -> str:
    return "\n".join(f"- {f}" for f in files)
