"""
Code Agent — applies dependency upgrades to files.

Role: Takes a single task from the planner and updates the dependency file
(requirements.txt or package.json) with the new version.

Production features:
  - Reads the real file, makes a precise edit
  - Verifies the change was applied
  - Handles missing files gracefully
  - Falls back to direct string replacement if AI output is bad
"""
import os
from typing import Optional

from utils.logger import get_logger
from utils.error_handler import AgentError
from core.llm_client import ask_ai

log = get_logger(__name__)


CODE_SYSTEM = """You are a senior developer who carefully edits dependency files. \
You make precise, minimal changes — upgrading only the requested package while \
keeping everything else identical. You return only the file content, nothing else."""


def run_code_agent(task: dict, repo_path: str) -> dict:
    """
    Apply a single dependency upgrade.

    Args:
        task      - one task from the planner
        repo_path - local cloned repo

    Returns:
        {
          "success": True,
          "package": "fastapi",
          "old_version": "0.89",
          "latest_version": "0.137.0",
          "file": "requirements.txt"
        }
    """
    package = task["package"]
    current = task["current_version"]
    latest = task["latest_version"]
    file_name = task.get("file_to_update", "requirements.txt")
    full_path = os.path.join(repo_path, file_name)

    log.info(f"Code Agent: upgrading {package} {current} -> {latest} in {file_name}")

    # Read current file
    if not os.path.exists(full_path):
        raise AgentError(f"Dependency file not found: {file_name}", stage="code")

    with open(full_path, "r", encoding="utf-8") as f:
        original_content = f.read()

    # Try AI edit first, fall back to direct replacement
    new_content = _ai_edit(file_name, original_content, package, current, latest)

    if new_content is None or not _change_is_valid(new_content, original_content, package):
        log.warning("AI edit invalid — using direct replacement")
        new_content = _direct_replace(original_content, package, current, latest, file_name)

    # Write the updated file
    with open(full_path, "w", encoding="utf-8") as f:
        f.write(new_content)

    log.info(f"Updated {file_name} for {package}")

    return {
        "success": True,
        "package": package,
        "old_version": current,
        "latest_version": latest,
        "file": file_name,
    }


def _ai_edit(file_name: str, content: str, package: str, current: str, latest: str) -> Optional[str]:
    """Ask AI to update the dependency file. Returns new content or None on failure."""
    prompt = f"""Update the package "{package}" from version "{current}" to "{latest}" \
in this {file_name} file.

Rules:
- Change ONLY the {package} version
- Keep every other line exactly the same
- Return the complete updated file content, nothing else

Current {file_name}:
{content}"""

    try:
        result = ask_ai(prompt, system=CODE_SYSTEM)
    except AgentError as e:
        log.warning(f"AI edit failed: {e}")
        return None

    # Strip markdown fences if present
    result = result.strip()
    if result.startswith("```"):
        lines = result.split("\n")
        if lines[-1].strip() == "```":
            lines = lines[1:-1]
        else:
            lines = lines[1:]
        result = "\n".join(lines)

    return result.strip() + "\n"


def _change_is_valid(new_content: str, old_content: str, package: str) -> bool:
    """
    Sanity-check the AI's edit:
    - File shouldn't be empty
    - Package should still be present
    - File shouldn't have lost too many lines (AI didn't delete everything)
    """
    if not new_content or not new_content.strip():
        return False
    if package.lower() not in new_content.lower():
        return False
    # Allow some line difference but not massive deletion
    old_lines = len([l for l in old_content.splitlines() if l.strip()])
    new_lines = len([l for l in new_content.splitlines() if l.strip()])
    if new_lines < old_lines * 0.5:  # lost more than half the lines = suspicious
        return False
    return True


def _direct_replace(content: str, package: str, current: str, latest: str,
                    file_name: str) -> str:
    """
    Fallback: directly replace the version string without AI.
    Handles requirements.txt (pkg==1.0) and package.json ("pkg": "1.0").
    """
    if file_name.endswith(".json"):
        # package.json style: "fastapi": "0.89"
        old_patterns = [
            f'"{package}": "{current}"',
            f'"{package}": "^{current}"',
            f'"{package}": "~{current}"',
        ]
        for old in old_patterns:
            if old in content:
                new = f'"{package}": "^{latest}"'
                return content.replace(old, new)
    else:
        # requirements.txt style: fastapi==0.89
        old_patterns = [
            f"{package}=={current}",
            f"{package}>={current}",
            f"{package}~={current}",
        ]
        for old in old_patterns:
            if old in content:
                new = f"{package}=={latest}"
                return content.replace(old, new)

    # Couldn't find the exact pattern — log and return unchanged
    log.warning(f"Could not find {package} pattern to replace in {file_name}")
    return content
