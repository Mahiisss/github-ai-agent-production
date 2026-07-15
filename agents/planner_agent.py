"""
Planner Agent — the decision maker.

Role: Takes scanner output, figures out what needs to be done, and prioritizes.
It NEVER writes code itself — it only analyzes and assigns tasks.

Flow:
  scanner output → fetch real latest versions → ask AI to prioritize → task plan

Output is a clean task list the other agents can execute.
"""
from config import config
from utils.logger import get_logger
from utils.error_handler import AgentError
from core.llm_client import ask_ai_json
from core.version_fetcher import get_outdated_packages

log = get_logger(__name__)


PLANNER_SYSTEM = """You are a senior DevOps planner AI. You analyze a repository's \
state and decide what maintenance tasks are needed, then prioritize them. \
You never write code — you only plan and assign. Always respond with valid JSON only."""


def run_planner(framework: str, packages: dict, test_framework: str = "pytest") -> dict:
    """
    Analyze the repo and produce a prioritized task plan.

    Args:
        framework      - Python / Node.js / etc.
        packages       - { "fastapi": "0.89", ... } current versions
        test_framework - pytest / jest

    Returns:
        {
          "tasks": [
            {
              "id": 1,
              "type": "dependency_upgrade",
              "package": "fastapi",
              "current_version": "0.89",
              "latest_version": "0.137.0",
              "priority": "high",
              "reason": "...",
              "file_to_update": "requirements.txt"
            }
          ]
        }
    """
    log.info(f"Planner analyzing {len(packages)} packages ({framework})")

    # Step 1: Get REAL latest versions (not AI guesses)
    outdated = get_outdated_packages(packages, framework)

    if not outdated:
        log.info("All packages up to date — no tasks")
        return {"tasks": []}

    log.info(f"{len(outdated)} outdated packages found")

    # Step 2: Decide which dependency file to update
    dep_file = _dependency_file_for(framework)

    # Step 3: Ask AI to prioritize (security > major > minor > patch)
    prompt = f"""These packages in a {framework} project are outdated:

{_format_outdated(outdated)}

For each package, assign a priority and a short reason. Consider:
- Large version jumps (major versions) = high priority
- Security-related packages = high priority
- Small patches = low priority

Return ONLY this JSON structure:
{{
  "tasks": [
    {{
      "id": 1,
      "type": "dependency_upgrade",
      "package": "<name>",
      "current_version": "<current>",
      "latest_version": "<latest>",
      "priority": "high|medium|low",
      "reason": "<short reason>",
      "file_to_update": "{dep_file}"
    }}
  ]
}}"""

    try:
        plan = ask_ai_json(prompt, system=PLANNER_SYSTEM)
    except AgentError as e:
        # If AI fails, fall back to a basic plan (still works!)
        log.warning(f"AI planning failed ({e}), using fallback plan")
        plan = _fallback_plan(outdated, dep_file)

    # Validate and clean the plan
    plan = _validate_plan(plan, outdated, dep_file)

    log.info(f"Planner created {len(plan['tasks'])} task(s)")
    return plan


def _dependency_file_for(framework: str) -> str:
    """Pick the right dependency file based on framework."""
    fw = framework.lower()
    node = ["node", "express", "javascript", "react", "vue", "next", "nest"]
    if any(x in fw for x in node):
        return "package.json"
    return "requirements.txt"


def _format_outdated(outdated: list) -> str:
    """Format the outdated list for the prompt."""
    lines = []
    for o in outdated:
        lines.append(f"- {o['package']}: {o['current_version']} -> {o['latest_version']}")
    return "\n".join(lines)


def _fallback_plan(outdated: list, dep_file: str) -> dict:
    """If AI fails, build a simple plan directly from the outdated list."""
    tasks = []
    for i, o in enumerate(outdated, 1):
        tasks.append({
            "id": i,
            "type": "dependency_upgrade",
            "package": o["package"],
            "current_version": o["current_version"],
            "latest_version": o["latest_version"],
            "priority": "medium",
            "reason": "Package is outdated",
            "file_to_update": dep_file,
        })
    return {"tasks": tasks}


def _validate_plan(plan: dict, outdated: list, dep_file: str) -> dict:
    """
    Make sure the AI's plan is valid and complete.
    Fixes missing fields, ensures every outdated package has a task.
    """
    if not isinstance(plan, dict) or "tasks" not in plan:
        return _fallback_plan(outdated, dep_file)

    tasks = plan.get("tasks", [])
    valid_packages = {o["package"]: o for o in outdated}
    cleaned = []

    for i, task in enumerate(tasks, 1):
        pkg = task.get("package")
        if pkg not in valid_packages:
            continue  # skip hallucinated packages

        original = valid_packages[pkg]
        cleaned.append({
            "id": i,
            "type": "dependency_upgrade",
            "package": pkg,
            "current_version": original["current_version"],   # use real value
            "latest_version": original["latest_version"],      # use real value
            "priority": task.get("priority", "medium"),
            "reason": task.get("reason", "Package is outdated"),
            "file_to_update": task.get("file_to_update", dep_file),
        })

    # Make sure no outdated package was dropped by the AI
    covered = {t["package"] for t in cleaned}
    for o in outdated:
        if o["package"] not in covered:
            cleaned.append({
                "id": len(cleaned) + 1,
                "type": "dependency_upgrade",
                "package": o["package"],
                "current_version": o["current_version"],
                "latest_version": o["latest_version"],
                "priority": "medium",
                "reason": "Package is outdated",
                "file_to_update": dep_file,
            })

    return {"tasks": cleaned}
