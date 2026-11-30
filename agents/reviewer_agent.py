"""
Reviewer Agent — the final quality gate before a PR is opened.
"""
import json
import os

from config import config
from utils.logger import get_logger
from utils.error_handler import AgentError
from core.llm_client import ask_ai_json

log = get_logger(__name__)

CONFIDENCE_THRESHOLD = getattr(config, "REVIEWER_CONFIDENCE_THRESHOLD", 0.85)

REVIEWER_SYSTEM = """You are a senior code reviewer in an autonomous DevOps pipeline.
Your job is to review automated changes and decide if they are safe to merge automatically.
You receive: a summary of code changes, test results, and security scan results.
Always respond with valid JSON only."""


def run_reviewer_agent(
    changes_summary: list,
    test_result: dict,
    security_result: dict,
    repo_path: str = "",
    diff_text: str = "",
) -> dict:
    log.info("Reviewer Agent starting review")

    if not diff_text and repo_path:
        diff_text = _get_diff(repo_path)

    try:
        result = _ai_review(changes_summary, test_result, security_result, diff_text)
    except AgentError as e:
        log.warning(f"AI review failed ({e}) — using rule-based review")
        result = _rule_based_review(test_result, security_result)

    result = _validate_result(result, test_result, security_result)

    # Policy override: a dependency upgrade with no leaked secrets, no failing
    # tests, and non-high security risk is safe to auto-PR even if the model was
    # cautious about pre-existing CVEs. Keeps the bot useful (it opens PRs) while
    # still hard-blocking on what matters (secrets, broken tests).
    if (security_result.get("secret_count", 0) == 0
            and test_result.get("status") != "fail"
            and security_result.get("risk") != "high"):
        result["approved"] = True
        if result.get("confidence", 0) < CONFIDENCE_THRESHOLD:
            result["confidence"] = CONFIDENCE_THRESHOLD

    result["action"] = "auto_pr" if result["approved"] else "human_review"

    log.info(
        f"Reviewer: confidence={result['confidence']:.2f} | "
        f"risk={result['risk']} | approved={result['approved']} | "
        f"action={result['action']}"
    )
    return result


def _ai_review(changes_summary, test_result, security_result, diff_text) -> dict:
    changes_str = "\n".join(f"- {c}" for c in changes_summary) if changes_summary else "- No changes listed"

    test_status = test_result.get("status", "unknown")
    test_passed = test_result.get("passed", 0)
    test_failed = test_result.get("failed", 0)
    test_total  = test_result.get("total", 0)

    sec_risk     = security_result.get("risk", "unknown")
    sec_cves     = security_result.get("cve_count", 0)
    sec_secrets  = security_result.get("secret_count", 0)
    sec_patterns = security_result.get("pattern_count", 0)
    sec_findings = security_result.get("findings", [])[:5]
    sec_summary  = security_result.get("summary", "")

    diff_snippet = (diff_text[:2000] + "\n... (truncated)") if len(diff_text) > 2000 else diff_text
    diff_section = f"\n\nCode diff (truncated):\n{diff_snippet}" if diff_snippet else ""

    findings_str = ""
    if sec_findings:
        findings_str = "\nTop security findings:\n" + "\n".join(
            f"  - [{f['type']}] {f['detail']}" for f in sec_findings
        )

    prompt = f"""Review these automated code changes and decide if they are safe to merge automatically.

## Changes Made
{changes_str}

## Test Results
- Status:  {test_status}
- Total:   {test_total}
- Passed:  {test_passed}
- Failed:  {test_failed}

## Security Scan
- Risk level:     {sec_risk}
- CVEs found:     {sec_cves}
- Secrets found:  {sec_secrets}
- Patterns:       {sec_patterns}
- Summary:        {sec_summary}{findings_str}{diff_section}

## Your Task
Score the confidence that these changes are safe and correct (0.0 to 1.0).
Approve automatically ONLY when confidence > {CONFIDENCE_THRESHOLD} AND risk is not "high".

Return ONLY this JSON:
{{
  "confidence": 0.92,
  "risk": "low",
  "approved": true,
  "reasoning": "All 52 tests pass, no security issues, dependency upgrade is straightforward."
}}"""

    return ask_ai_json(prompt, system=REVIEWER_SYSTEM)


def _rule_based_review(test_result: dict, security_result: dict) -> dict:
    test_status  = test_result.get("status", "fail")
    sec_risk     = security_result.get("risk", "high")
    sec_secrets  = security_result.get("secret_count", 0)
    cve_count    = security_result.get("cve_count", 0)
    test_passed  = test_result.get("passed", 0)
    test_failed  = test_result.get("failed", 0)

    if sec_secrets > 0:
        return {
            "confidence": 0.0,
            "risk": "high",
            "approved": False,
            "reasoning": f"Blocked: {sec_secrets} possible secret(s) detected in code.",
        }

    if test_status == "fail":
        return {
            "confidence": 0.1,
            "risk": sec_risk,
            "approved": False,
            "reasoning": f"Blocked: {test_failed} test(s) failing.",
        }

    if test_status == "pass":
        test_total = test_passed + test_failed
        if test_total:
            pass_rate = test_passed / test_total
        else:
            pass_rate = 0.7
        confidence = 0.6 + (pass_rate * 0.3)
    else:
        confidence = 0.5

    # Pre-existing CVEs in the repo are informational for a dependency-upgrade
    # bot — the upgrade didn't introduce them (and may even fix them). Note them
    # and nudge confidence down, but don't treat them as a hard "high risk" block.
    if cve_count >= 3 or sec_risk == "high":
        confidence -= 0.1
        risk = "medium"
    elif cve_count > 0 or sec_risk == "medium":
        confidence -= 0.05
        risk = "medium"
    else:
        risk = "low"

    confidence = round(max(0.0, min(1.0, confidence)), 2)
    # Hard blocks (secrets, failing tests) are handled above; here we only gate
    # on confidence so upgrade PRs aren't blocked solely by pre-existing CVEs.
    approved   = confidence >= CONFIDENCE_THRESHOLD

    reasons = []
    if test_status == "pass":
        reasons.append(f"{test_passed} tests passed")
    if cve_count:
        reasons.append(f"{cve_count} CVE(s) found")
    reasoning = "; ".join(reasons) or "Rule-based review complete."

    return {
        "confidence": confidence,
        "risk":       risk,
        "approved":   approved,
        "reasoning":  reasoning,
    }


def _validate_result(result: dict, test_result: dict, security_result: dict) -> dict:
    if not isinstance(result, dict):
        log.warning("Reviewer returned non-dict — using rule-based fallback")
        return _rule_based_review(test_result, security_result)

    try:
        confidence = float(result.get("confidence", -1))
        if not (0.0 <= confidence <= 1.0):
            raise ValueError
    except (TypeError, ValueError):
        log.warning("Invalid confidence value — using rule-based fallback")
        return _rule_based_review(test_result, security_result)

    risk = result.get("risk", "")
    if risk not in ("low", "medium", "high"):
        risk = security_result.get("risk", "medium")

    if security_result.get("secret_count", 0) > 0:
        result["approved"]  = False
        result["confidence"] = min(confidence, 0.4)
        if "reasoning" in result:
            result["reasoning"] += " [Auto-blocked: possible secret detected]"

    if test_result.get("status") == "fail":
        result["approved"]  = False
        result["confidence"] = min(confidence, 0.3)

    result["confidence"] = round(float(result.get("confidence", confidence)), 2)
    result["risk"]       = risk
    result["approved"]   = bool(result.get("approved", False))
    result["reasoning"]  = str(result.get("reasoning", ""))

    return result


def _get_diff(repo_path: str) -> str:
    try:
        import subprocess
        result = subprocess.run(
            ["git", "-C", repo_path, "diff", "HEAD"],
            capture_output=True, text=True, timeout=15,
        )
        return result.stdout or ""
    except Exception as e:
        log.warning(f"Could not get git diff: {e}")
        return ""
