"""
Unified LLM client — single place where all agents talk to the AI.

Why this matters:
  - All agents call ask_ai() — they don't care if it's Claude or Groq
  - Automatic retry on failure
  - Automatic fallback to Groq if Claude fails
  - JSON parsing helper built in
  - Change the model in ONE place, all agents update
"""
import json
import threading
from config import config
from utils.logger import get_logger
from utils.error_handler import retry, AgentError

log = get_logger(__name__)

# Lazy-loaded clients
_claude_client = None
_groq_client = None

# ─── AI Cost Tracking ───────────────────────────────────────
# Tracks token usage and estimated cost across all calls (thread-safe).
_cost_lock = threading.Lock()
_cost_stats = {
    "claude_calls": 0,
    "claude_input_tokens": 0,
    "claude_output_tokens": 0,
    "groq_calls": 0,
    "groq_input_tokens": 0,
    "groq_output_tokens": 0,
}


def _record_usage(provider: str, input_tokens: int, output_tokens: int):
    """Record token usage for cost tracking. Never crashes the pipeline."""
    try:
        with _cost_lock:
            _cost_stats[f"{provider}_calls"] += 1
            _cost_stats[f"{provider}_input_tokens"] += int(input_tokens or 0)
            _cost_stats[f"{provider}_output_tokens"] += int(output_tokens or 0)
    except Exception:
        pass


def get_cost_stats() -> dict:
    """Return call counts, token totals, and estimated USD cost (for /metrics)."""
    with _cost_lock:
        s = dict(_cost_stats)

    claude_cost = (
        s["claude_input_tokens"] / 1_000_000 * config.CLAUDE_INPUT_COST_PER_MTOK
        + s["claude_output_tokens"] / 1_000_000 * config.CLAUDE_OUTPUT_COST_PER_MTOK
    )
    groq_cost = (
        s["groq_input_tokens"] / 1_000_000 * config.GROQ_INPUT_COST_PER_MTOK
        + s["groq_output_tokens"] / 1_000_000 * config.GROQ_OUTPUT_COST_PER_MTOK
    )
    s["estimated_cost_usd"] = round(claude_cost + groq_cost, 4)
    return s


def _get_claude():
    global _claude_client
    if _claude_client is None:
        from anthropic import Anthropic
        _claude_client = Anthropic(api_key=config.ANTHROPIC_API_KEY)
    return _claude_client


def _get_groq():
    global _groq_client
    if _groq_client is None:
        from groq import Groq
        _groq_client = Groq(api_key=config.GROQ_API_KEY)
    return _groq_client


@retry(max_attempts=config.MAX_RETRIES, delay=config.RETRY_DELAY_SECONDS)
def _call_claude(prompt: str, system: str = "") -> str:
    """Call Claude API with retry."""
    client = _get_claude()
    messages = [{"role": "user", "content": prompt}]

    kwargs = {
        "model": config.CLAUDE_MODEL,
        "max_tokens": config.CLAUDE_MAX_TOKENS,
        "temperature": config.CLAUDE_TEMPERATURE,
        "messages": messages,
    }
    if system:
        kwargs["system"] = system

    response = client.messages.create(**kwargs)

    # Track usage for cost metrics
    usage = getattr(response, "usage", None)
    if usage is not None:
        _record_usage("claude",
                      getattr(usage, "input_tokens", 0),
                      getattr(usage, "output_tokens", 0))

    return response.content[0].text


@retry(max_attempts=config.MAX_RETRIES, delay=config.RETRY_DELAY_SECONDS)
def _call_groq(prompt: str, system: str = "") -> str:
    """Call Groq API with retry (fallback)."""
    client = _get_groq()
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    response = client.chat.completions.create(
        model=config.GROQ_MODEL,
        messages=messages,
        temperature=config.CLAUDE_TEMPERATURE,
    )

    # Track usage for cost metrics
    usage = getattr(response, "usage", None)
    if usage is not None:
        _record_usage("groq",
                      getattr(usage, "prompt_tokens", 0),
                      getattr(usage, "completion_tokens", 0))

    return response.choices[0].message.content


def ask_ai(prompt: str, system: str = "") -> str:
    """
    Main function all agents use to talk to AI.
    Tries Claude first, falls back to Groq if it fails.

    Returns the raw text response.
    """
    # Try Claude first (if key exists)
    if config.ANTHROPIC_API_KEY:
        try:
            return _call_claude(prompt, system)
        except Exception as e:
            log.warning(f"Claude failed: {e}")
            if not config.USE_GROQ_FALLBACK or not config.GROQ_API_KEY:
                raise AgentError(f"Claude failed and no fallback: {e}", stage="llm")
            log.info("Falling back to Groq...")

    # Use Groq (fallback or primary if no Claude key)
    if config.GROQ_API_KEY:
        try:
            return _call_groq(prompt, system)
        except Exception as e:
            raise AgentError(f"Groq failed: {e}", stage="llm")

    raise AgentError("No AI provider configured (set ANTHROPIC_API_KEY or GROQ_API_KEY)", stage="llm")


def ask_ai_json(prompt: str, system: str = "") -> dict:
    """
    Like ask_ai() but expects and parses a JSON response.
    Handles markdown code fences automatically.

    Returns parsed dict. Raises AgentError if JSON is invalid.
    """
    raw = ask_ai(prompt, system)
    return _parse_json(raw)


def _parse_json(raw: str) -> dict:
    """Extract and parse JSON from a model response (handles ```json fences)."""
    text = raw.strip()

    # Remove markdown code fences
    if text.startswith("```"):
        lines = text.split("\n")
        # drop first line (```json) and last line (```)
        if lines[-1].strip() == "```":
            lines = lines[1:-1]
        else:
            lines = lines[1:]
        text = "\n".join(lines)

    text = text.strip()

    # Try 1: strict parse
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # Try 2: allow raw control characters (common when JSON values contain
    # multi-line code with literal newlines instead of \n escapes)
    try:
        return json.loads(text, strict=False)
    except json.JSONDecodeError:
        pass

    # Try 3: extract the outermost {...} block and retry both ways
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1:
        candidate = text[start:end + 1]
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            pass
        try:
            return json.loads(candidate, strict=False)
        except json.JSONDecodeError as e:
            raise AgentError(
                f"AI returned invalid JSON: {e}. Raw: {text[:200]}", stage="json_parse"
            )

    raise AgentError(f"AI returned invalid JSON (no object found). Raw: {text[:200]}",
                     stage="json_parse")
