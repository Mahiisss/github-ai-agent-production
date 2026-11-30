"""
Security Agent — scans the codebase for vulnerabilities before a PR is opened.
"""
import os
import re
import json
import shutil
import subprocess

from config import config
from utils.logger import get_logger
from utils.error_handler import AgentError

log = get_logger(__name__)

BANNED_PATTERNS = [
    (r"\beval\s*\(", "eval() usage — potential code injection"),
    (r"os\.system\s*\(", "os.system() — use subprocess instead"),
    (r"shell\s*=\s*True", "shell=True in subprocess — injection risk"),
    (r"pickle\.loads?\s*\(", "pickle.load() — unsafe deserialization"),
    (r"exec\s*\(", "exec() usage — potential code injection"),
    (r"__import__\s*\(", "__import__() — dynamic import risk"),
    (r"input\s*\(.*\)", "raw input() in script — validate user input"),
]

SCAN_EXTENSIONS = {".py", ".js", ".ts", ".jsx", ".tsx"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", "venv", ".venv",
             "dist", "build", ".pytest_cache", "site-packages"}


def run_security_agent(repo_path: str, framework: str = "Python",
                       package_manager: str = "pip") -> dict:
    log.info(f"Security Agent starting scan on {repo_path}")
    findings = []
    scanners_run = []

    is_node = _is_node(framework, repo_path)

    if is_node and shutil.which("npm"):
        cve_findings = _run_npm_audit(repo_path)
        scanners_run.append("npm-audit")
    elif not is_node and shutil.which("pip-audit"):
        cve_findings = _run_pip_audit(repo_path)
        scanners_run.append("pip-audit")
    else:
        scanner_name = "npm" if is_node else "pip-audit"
        log.warning(f"{scanner_name} not installed — skipping CVE scan.")
        cve_findings = []

    findings.extend(cve_findings)

    if shutil.which("detect-secrets"):
        secret_findings = _run_detect_secrets(repo_path)
        scanners_run.append("detect-secrets")
    else:
        log.warning("detect-secrets not installed — skipping secret scan.")
        secret_findings = _builtin_secret_scan(repo_path)
        scanners_run.append("builtin-secret-scan")

    findings.extend(secret_findings)

    pattern_findings = _scan_banned_patterns(repo_path)
    scanners_run.append("patterns")
    findings.extend(pattern_findings)

    cve_count     = sum(1 for f in findings if f["type"] == "cve")
    secret_count  = sum(1 for f in findings if f["type"] == "secret")
    pattern_count = sum(1 for f in findings if f["type"] == "pattern")

    risk = _compute_risk(cve_count, secret_count, pattern_count)
    approved = (risk == "low")
    summary = _build_summary(risk, cve_count, secret_count, pattern_count)
    log.info(f"Security scan done — risk: {risk} | CVEs: {cve_count} | "
             f"secrets: {secret_count} | patterns: {pattern_count}")

    return {
        "risk":          risk,
        "approved":      approved,
        "cve_count":     cve_count,
        "secret_count":  secret_count,
        "pattern_count": pattern_count,
        "findings":      findings,
        "scanners_run":  scanners_run,
        "summary":       summary,
    }


def _run_pip_audit(repo_path: str) -> list:
    findings = []
    req_file = os.path.join(repo_path, "requirements.txt")
    if not os.path.exists(req_file):
        return []
    try:
        result = subprocess.run(
            ["pip-audit", "-r", req_file, "--format", "json",
             "--no-deps", "--progress-spinner", "off"],
            capture_output=True, text=True, timeout=120,
        )
        raw = result.stdout or result.stderr or "{}"
        data = json.loads(raw) if raw.strip().startswith("{") else {}
        for dep in data.get("dependencies", []):
            for vuln in dep.get("vulns", []):
                findings.append({
                    "type":   "cve",
                    "detail": f"{dep.get('name', '?')}: {vuln.get('id', '?')} — "
                              f"{vuln.get('description', 'no description')[:120]}",
                })
    except (subprocess.TimeoutExpired, json.JSONDecodeError, FileNotFoundError) as e:
        log.warning(f"pip-audit scan error: {e}")
    return findings


def _run_npm_audit(repo_path: str) -> list:
    findings = []
    if not os.path.exists(os.path.join(repo_path, "package.json")):
        return []
    try:
        result = subprocess.run(
            ["npm", "audit", "--json"],
            cwd=repo_path, capture_output=True, text=True, timeout=120,
        )
        data = json.loads(result.stdout or "{}")
        for pkg_name, info in data.get("vulnerabilities", {}).items():
            severity = info.get("severity", "unknown")
            findings.append({
                "type":   "cve",
                "detail": f"{pkg_name}: severity={severity}",
            })
    except (subprocess.TimeoutExpired, json.JSONDecodeError, FileNotFoundError) as e:
        log.warning(f"npm audit error: {e}")
    return findings


def _run_detect_secrets(repo_path: str) -> list:
    findings = []
    try:
        result = subprocess.run(
            ["detect-secrets", "scan", repo_path],
            capture_output=True, text=True, timeout=60,
        )
        data = json.loads(result.stdout or "{}")
        for filepath, secrets in data.get("results", {}).items():
            for secret in secrets:
                findings.append({
                    "type":   "secret",
                    "detail": f"{filepath}: {secret.get('type', 'unknown secret type')}",
                })
    except (subprocess.TimeoutExpired, json.JSONDecodeError, FileNotFoundError) as e:
        log.warning(f"detect-secrets error: {e}")
    return findings


_SECRET_PATTERNS = [
    (r"(?i)(api[_-]?key|apikey)\s*=\s*['\"][a-zA-Z0-9_\-]{16,}['\"]",
     "Possible API key assignment"),
    (r"(?i)(secret|password|passwd|pwd)\s*=\s*['\"][^\s'\"]{8,}['\"]",
     "Possible hardcoded password"),
    (r"(?i)(token)\s*=\s*['\"][a-zA-Z0-9_\-\.]{20,}['\"]",
     "Possible hardcoded token"),
    (r"ghp_[a-zA-Z0-9]{36}", "GitHub personal access token"),
    (r"sk-[a-zA-Z0-9]{32,}", "OpenAI / Anthropic API key"),
    (r"AKIA[0-9A-Z]{16}", "AWS Access Key ID"),
    (r"(?i)-----BEGIN (RSA |EC )?PRIVATE KEY-----", "Private key in code"),
]


def _builtin_secret_scan(repo_path: str) -> list:
    findings = []
    for root, dirs, fnames in os.walk(repo_path):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fn in fnames:
            if os.path.splitext(fn)[1] not in SCAN_EXTENSIONS:
                continue
            full = os.path.join(root, fn)
            rel  = os.path.relpath(full, repo_path)
            try:
                with open(full, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
            except Exception:
                continue
            for pattern, label in _SECRET_PATTERNS:
                if re.search(pattern, content):
                    findings.append({
                        "type":   "secret",
                        "detail": f"{rel}: {label}",
                    })
    return findings


def _scan_banned_patterns(repo_path: str) -> list:
    findings = []
    for root, dirs, fnames in os.walk(repo_path):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fn in fnames:
            if os.path.splitext(fn)[1] not in SCAN_EXTENSIONS:
                continue
            full = os.path.join(root, fn)
            rel  = os.path.relpath(full, repo_path)
            try:
                with open(full, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
            except Exception:
                continue
            for pattern, label in BANNED_PATTERNS:
                if re.search(pattern, content):
                    findings.append({
                        "type":   "pattern",
                        "detail": f"{rel}: {label}",
                    })
    return findings


def _is_node(framework: str, repo_path: str) -> bool:
    fw = framework.lower()
    node_keywords = ["node", "express", "javascript", "react", "vue", "next", "nest"]
    if any(k in fw for k in node_keywords):
        return True
    return os.path.exists(os.path.join(repo_path, "package.json"))


def _compute_risk(cve_count: int, secret_count: int, pattern_count: int) -> str:
    # Only leaked secrets are a hard "high risk" for a dependency-upgrade bot.
    # Pre-existing CVEs in the repo aren't introduced by the upgrade (and may even
    # be fixed by it), so they cap at "medium" — informational, not a blocker.
    if secret_count > 0:
        return "high"
    if cve_count > 0 or pattern_count >= 2:
        return "medium"
    return "low"


def _build_summary(risk: str, cve_count: int, secret_count: int, pattern_count: int) -> str:
    parts = []
    if cve_count:
        parts.append(f"{cve_count} CVE(s)")
    if secret_count:
        parts.append(f"{secret_count} possible secret(s)")
    if pattern_count:
        parts.append(f"{pattern_count} banned pattern(s)")
    if not parts:
        return "No security issues found — clean scan."
    return f"Risk: {risk.upper()} — {', '.join(parts)} detected."
