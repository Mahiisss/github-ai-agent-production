"""
Memory Store — lets the agent learn from past fixes + tracks job history.

Backend selection (automatic):
  - DATABASE_URL set (postgresql://...)  ->  PostgreSQL (production, multi-instance)
  - DATABASE_URL empty                    ->  SQLite local file (dev, single instance)

The public interface is identical either way — no other code changes needed
when you move to PostgreSQL. If the PostgreSQL connection fails, we fall back
to SQLite with a warning instead of crashing.
"""
import os
import json
import sqlite3
import hashlib
import threading
from datetime import datetime
from typing import Optional

from config import config
from utils.logger import get_logger

log = get_logger(__name__)

# Which backend is active: "postgres" or "sqlite"
_backend = None
_backend_lock = threading.Lock()


# ─── Backend selection ─────────────────────────────────────────────────────

def _pick_backend() -> str:
    """Decide once which backend to use. PG if configured + reachable."""
    global _backend
    with _backend_lock:
        if _backend is not None:
            return _backend

        url = config.DATABASE_URL
        if url.startswith("postgres"):
            try:
                import psycopg2  # noqa: F401
                # Try one connection to confirm it's reachable
                conn = psycopg2.connect(url, connect_timeout=5)
                conn.close()
                _backend = "postgres"
                log.info("Memory store: using PostgreSQL")
                return _backend
            except ImportError:
                log.warning("DATABASE_URL is set but psycopg2 not installed "
                            "(pip install psycopg2-binary) — falling back to SQLite")
            except Exception as e:
                log.warning(f"PostgreSQL connection failed ({e}) — falling back to SQLite")

        _backend = "sqlite"
        log.info(f"Memory store: using SQLite ({_db_path()})")
        return _backend


def _db_path() -> str:
    return os.environ.get("MEMORY_DB_PATH", config.MEMORY_DB_PATH)


def _connect():
    """Open a connection to whichever backend is active."""
    if _pick_backend() == "postgres":
        import psycopg2
        import psycopg2.extras
        conn = psycopg2.connect(config.DATABASE_URL)
        return conn
    conn = sqlite3.connect(_db_path())
    conn.row_factory = sqlite3.Row
    return conn


def _ph() -> str:
    """SQL placeholder for the active backend (%s for PG, ? for SQLite)."""
    return "%s" if _pick_backend() == "postgres" else "?"


def _rows_to_dicts(cursor, rows) -> list:
    """Convert DB rows to plain dicts for both backends."""
    if _pick_backend() == "postgres":
        cols = [d[0] for d in cursor.description]
        return [dict(zip(cols, r)) for r in rows]
    return [dict(r) for r in rows]


# ─── Schema ────────────────────────────────────────────────────────────────

_SQLITE_SCHEMA = """
    CREATE TABLE IF NOT EXISTS fix_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        repo TEXT,
        error_signature TEXT,
        root_cause TEXT,
        files_changed TEXT,
        fix_summary TEXT,
        framework TEXT,
        created_at TEXT
    );
    CREATE TABLE IF NOT EXISTS job_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        repo TEXT,
        job_type TEXT,
        status TEXT,
        details TEXT,
        pr_url TEXT,
        created_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_error_sig ON fix_history(error_signature);
"""

_PG_SCHEMA = """
    CREATE TABLE IF NOT EXISTS fix_history (
        id SERIAL PRIMARY KEY,
        repo TEXT,
        error_signature TEXT,
        root_cause TEXT,
        files_changed TEXT,
        fix_summary TEXT,
        framework TEXT,
        created_at TEXT
    );
    CREATE TABLE IF NOT EXISTS job_history (
        id SERIAL PRIMARY KEY,
        repo TEXT,
        job_type TEXT,
        status TEXT,
        details TEXT,
        pr_url TEXT,
        created_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_error_sig ON fix_history(error_signature);
"""


def init_memory():
    """Create tables if they don't exist. Safe to call every startup."""
    try:
        conn = _connect()
        try:
            if _pick_backend() == "postgres":
                cur = conn.cursor()
                cur.execute(_PG_SCHEMA)
            else:
                conn.executescript(_SQLITE_SCHEMA)
            conn.commit()
            log.info("Memory store initialized")
        finally:
            conn.close()
    except Exception as e:
        log.warning(f"Could not initialize memory store: {e}")


# ─── Error signatures ──────────────────────────────────────────────────────

def _error_signature(error_logs: str, framework: str) -> str:
    """
    Create a stable 'signature' for an error so similar errors match.
    Uses key error lines (assertions, exceptions) rather than the full log.
    """
    key_lines = []
    for line in error_logs.splitlines():
        line = line.strip()
        if any(marker in line for marker in
               ["assert", "Error", "Exception", "FAILED", "expected", "!="]):
            key_lines.append(line)

    signature_text = framework + "|" + "|".join(key_lines[:10])
    return hashlib.sha256(signature_text.encode()).hexdigest()[:16]


# ─── Fix memory ────────────────────────────────────────────────────────────

def remember_fix(repo: str, error_logs: str, root_cause: str,
                 files_changed: list, framework: str):
    """Save a successful fix so we can recall it later."""
    try:
        signature = _error_signature(error_logs, framework)
        p = _ph()
        conn = _connect()
        try:
            cur = conn.cursor()
            cur.execute(
                f"""INSERT INTO fix_history
                   (repo, error_signature, root_cause, files_changed,
                    fix_summary, framework, created_at)
                   VALUES ({p}, {p}, {p}, {p}, {p}, {p}, {p})""",
                (repo, signature, root_cause, json.dumps(files_changed),
                 root_cause, framework, datetime.utcnow().isoformat()),
            )
            conn.commit()
            log.info(f"Remembered fix for signature {signature}")
        finally:
            conn.close()
    except Exception as e:
        log.warning(f"Could not save to memory: {e}")


def recall_similar_fix(error_logs: str, framework: str) -> Optional[dict]:
    """
    Look for a past fix matching this error.
    Returns the most recent matching fix, or None.
    """
    try:
        signature = _error_signature(error_logs, framework)
        p = _ph()
        conn = _connect()
        try:
            cur = conn.cursor()
            cur.execute(
                f"""SELECT root_cause, files_changed, fix_summary FROM fix_history
                   WHERE error_signature = {p} AND framework = {p}
                   ORDER BY created_at DESC LIMIT 1""",
                (signature, framework),
            )
            row = cur.fetchone()
            if row:
                rows = _rows_to_dicts(cur, [row])
                r = rows[0]
                log.info(f"Found similar past fix (signature {signature})")
                return {
                    "root_cause": r["root_cause"],
                    "files_changed": json.loads(r["files_changed"]),
                    "fix_summary": r["fix_summary"],
                }
        finally:
            conn.close()
    except Exception as e:
        log.warning(f"Could not read from memory: {e}")
    return None


# ─── Job history ───────────────────────────────────────────────────────────

def log_job(repo: str, job_type: str, status: str,
            details: str = "", pr_url: str = ""):
    """Record a job (any agent run) for history and analytics."""
    try:
        p = _ph()
        conn = _connect()
        try:
            cur = conn.cursor()
            cur.execute(
                f"""INSERT INTO job_history
                   (repo, job_type, status, details, pr_url, created_at)
                   VALUES ({p}, {p}, {p}, {p}, {p}, {p})""",
                (repo, job_type, status, details, pr_url,
                 datetime.utcnow().isoformat()),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as e:
        log.warning(f"Could not log job: {e}")


def get_recent_jobs(limit: int = 20) -> list:
    """Get recent job history for a dashboard/status view."""
    try:
        p = _ph()
        conn = _connect()
        try:
            cur = conn.cursor()
            cur.execute(
                f"SELECT * FROM job_history ORDER BY created_at DESC LIMIT {p}",
                (limit,),
            )
            rows = cur.fetchall()
            return _rows_to_dicts(cur, rows)
        finally:
            conn.close()
    except Exception as e:
        log.warning(f"Could not read jobs: {e}")
        return []


def get_stats() -> dict:
    """Get summary stats for a dashboard."""
    try:
        conn = _connect()
        try:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM job_history")
            total = cur.fetchone()[0]
            cur.execute(
                "SELECT COUNT(*) FROM job_history WHERE status IN ('success', 'fixed')"
            )
            success = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM fix_history")
            fixes = cur.fetchone()[0]
            return {
                "total_jobs": total,
                "successful_jobs": success,
                "fixes_learned": fixes,
                "backend": _pick_backend(),
            }
        finally:
            conn.close()
    except Exception as e:
        log.warning(f"Could not read stats: {e}")
        return {"total_jobs": 0, "successful_jobs": 0, "fixes_learned": 0,
                "backend": "unavailable"}
