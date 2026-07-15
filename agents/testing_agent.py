"""
Testing Agent — runs the repo's tests and reports results.

Role: After any code change, run tests to verify nothing broke.

Production features:
  - Auto-detects test command from framework
  - Timeout protection (won't hang forever)
  - Parses pass/fail counts from output
  - Handles "no tests", "framework not installed" gracefully
  - Never crashes — always returns a clean result
"""
import os
import re
import subprocess

from config import config
from utils.logger import get_logger

log = get_logger(__name__)

NODE_FRAMEWORKS = ["node", "express", "javascript", "react", "vue", "next", "nest"]


def run_testing_agent(repo_path: str, framework: str = "Python",
                      test_framework: str = "pytest") -> dict:
    """
    Run tests and return structured results.

    Returns:
        {
          "status": "pass" | "fail" | "no_tests" | "error",
          "total": int,
          "passed": int,
          "failed": int,
          "command": str,
          "raw_output": str
        }
    """
    command = _build_test_command(framework, test_framework, repo_path)

    if command is None:
        log.warning("No test command could be determined")
        return _result("no_tests", 0, 0, 0, None, "No test framework detected")

    log.info(f"Running tests: {' '.join(command)}")

    try:
        result = subprocess.run(
            command,
            cwd=repo_path,
            capture_output=True,
            text=True,
            timeout=config.TEST_TIMEOUT_SECONDS,
        )
        raw_output = (result.stdout or "") + "\n" + (result.stderr or "")
    except subprocess.TimeoutExpired:
        log.error(f"Tests timed out after {config.TEST_TIMEOUT_SECONDS}s")
        return _result("error", 0, 0, 0, " ".join(command),
                       f"Tests timed out after {config.TEST_TIMEOUT_SECONDS}s")
    except FileNotFoundError:
        log.error(f"Test command not found: {command[0]}")
        return _result("error", 0, 0, 0, " ".join(command),
                       f"Command '{command[0]}' not found — is it installed?")

    # Check for "framework not installed" (common case)
    if "No module named" in raw_output or "command not found" in raw_output:
        log.warning("Test framework not installed in repo environment")
        return _result("no_tests", 0, 0, 0, " ".join(command),
                       raw_output)

    parsed = _parse_output(raw_output, test_framework)
    parsed["command"] = " ".join(command)
    parsed["raw_output"] = raw_output

    log.info(f"Tests: {parsed['passed']} passed, {parsed['failed']} failed "
             f"(status: {parsed['status']})")

    return parsed


def _build_test_command(framework: str, test_framework: str, repo_path: str):
    """Decide which test command to run."""
    fw = framework.lower()
    tf = test_framework.lower()

    # Node.js
    if any(x in fw for x in NODE_FRAMEWORKS) or "jest" in tf or "mocha" in tf:
        if os.path.exists(os.path.join(repo_path, "package.json")):
            return ["npm", "test"]

    # Python (default)
    if "python" in fw or "pytest" in tf or "fastapi" in fw or \
       "django" in fw or "flask" in fw or "streamlit" in fw:
        return ["python", "-m", "pytest", "-v", "--tb=short"]

    # Generic fallback
    if "pytest" in tf:
        return ["python", "-m", "pytest", "-v", "--tb=short"]

    return None


def _parse_output(output: str, test_framework: str) -> dict:
    """Extract pass/fail counts from test output."""
    passed = failed = 0

    # pytest: "5 passed, 2 failed" / "52 passed"
    p = re.search(r"(\d+) passed", output)
    f = re.search(r"(\d+) failed", output)
    e = re.search(r"(\d+) error", output)

    if p:
        passed = int(p.group(1))
    if f:
        failed = int(f.group(1))
    if e:
        failed += int(e.group(1))

    total = passed + failed

    if total == 0:
        status = "no_tests"
    elif failed == 0:
        status = "pass"
    else:
        status = "fail"

    return {"status": status, "total": total, "passed": passed, "failed": failed}


def _result(status, total, passed, failed, command, raw_output) -> dict:
    """Build a result dict."""
    return {
        "status": status,
        "total": total,
        "passed": passed,
        "failed": failed,
        "command": command,
        "raw_output": raw_output,
    }
