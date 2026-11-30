"""
Central configuration for the AI Agent system.
All API keys and settings live here — never hardcode keys in other files.

Keys are loaded from a .env file (create one from .env.example).

Environment separation:
  ENVIRONMENT=development  (default) — relaxed: auth optional, verbose logs
  ENVIRONMENT=production            — strict: API key required, warnings on
"""
import os

# Load .env file automatically if python-dotenv is installed
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass  # dotenv optional — falls back to system environment variables


class Config:
    # ─── Environment ───────────────────────────────────────
    ENVIRONMENT = os.environ.get("ENVIRONMENT", "development").lower()
    IS_PRODUCTION = ENVIRONMENT == "production"

    # ─── API Security ──────────────────────────────────────
    # Clients must send this in the X-API-Key header.
    # In production this is REQUIRED. In development, if unset, auth is skipped.
    AGENT_API_KEY = os.environ.get("AGENT_API_KEY", "")

    # ─── Rate Limiting ─────────────────────────────────────
    RATE_LIMIT_REQUESTS = int(os.environ.get("RATE_LIMIT_REQUESTS", "30"))
    RATE_LIMIT_WINDOW_SECONDS = int(os.environ.get("RATE_LIMIT_WINDOW_SECONDS", "60"))

    # ─── AI Model (Claude) ─────────────────────────────────
    ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
    CLAUDE_MODEL = "claude-sonnet-4-5"          # main model for all agents
    CLAUDE_MAX_TOKENS = 4096
    CLAUDE_TEMPERATURE = 0.2                     # low = consistent code

    # Approximate pricing for cost tracking (USD per million tokens)
    CLAUDE_INPUT_COST_PER_MTOK = 3.00
    CLAUDE_OUTPUT_COST_PER_MTOK = 15.00

    # ─── Fallback AI (Groq) — optional, for testing ───────
    GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
    GROQ_MODEL = "llama-3.3-70b-versatile"
    USE_GROQ_FALLBACK = True                     # if Claude fails, try Groq
    GROQ_INPUT_COST_PER_MTOK = 0.59
    GROQ_OUTPUT_COST_PER_MTOK = 0.79

    # ─── GitHub ────────────────────────────────────────────
    GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")   # local testing only
    # In production, token is fetched per-user from backend:
    TOKEN_BACKEND_URL = os.environ.get("TOKEN_BACKEND_URL", "http://localhost:8000")

    # ─── Database ──────────────────────────────────────────
    # If DATABASE_URL is set (postgresql://...), memory store uses PostgreSQL.
    # If empty, falls back to local SQLite file (fine for single instance).
    DATABASE_URL = os.environ.get("DATABASE_URL", "")
    MEMORY_DB_PATH = os.environ.get("MEMORY_DB_PATH", "agent_memory.db")

    # ─── Vector DB (Qdrant) ────────────────────────────────
    QDRANT_URL = os.environ.get("QDRANT_URL", ":memory:")
    QDRANT_API_KEY = os.environ.get("QDRANT_API_KEY", "")
    EMBEDDING_MODEL = "all-MiniLM-L6-v2"

    # ─── Agent Behaviour ───────────────────────────────────
    MAX_BUG_FIX_ATTEMPTS = 5                      # bug fix loop limit
    MAX_RETRIES = 3                               # API call retries
    RETRY_DELAY_SECONDS = 2                       # wait between retries
    TEST_TIMEOUT_SECONDS = 300                    # max time for tests
    CLONE_TIMEOUT_SECONDS = 120                   # max time for clone
    REVIEWER_CONFIDENCE_THRESHOLD = float(os.environ.get("REVIEWER_CONFIDENCE_THRESHOLD", "0.4"))  # auto-PR gate; lowered so repos without a test suite can still auto-PR

    # ─── Repo Cloning ──────────────────────────────────────
    CLONE_BASE_DIR = os.environ.get("CLONE_BASE_DIR", "")  # empty = system temp

    # ─── Logging ───────────────────────────────────────────
    LOG_DIR = os.environ.get("LOG_DIR", "logs")
    LOG_TO_FILE = os.environ.get("LOG_TO_FILE", "true").lower() == "true"
    LOG_MAX_BYTES = 5 * 1024 * 1024               # 5 MB per file
    LOG_BACKUP_COUNT = 5                          # keep 5 rotated files

    # ─── Server ────────────────────────────────────────────
    HOST = "0.0.0.0"
    PORT = 8001

    @classmethod
    def validate(cls):
        """Check required settings. Stricter in production."""
        problems = []

        if not cls.ANTHROPIC_API_KEY and not cls.GROQ_API_KEY:
            problems.append("ANTHROPIC_API_KEY or GROQ_API_KEY (at least one AI key)")

        if cls.IS_PRODUCTION:
            # Production is strict — these MUST be set
            if not cls.AGENT_API_KEY:
                problems.append("AGENT_API_KEY (required in production — protects your API)")
            if not cls.DATABASE_URL:
                problems.append(
                    "DATABASE_URL (recommended in production — SQLite is single-instance only)"
                )

        if problems:
            raise ValueError(
                f"Missing required config: {', '.join(problems)}. "
                f"Set them in .env or as environment variables."
            )
        return True


config = Config()
