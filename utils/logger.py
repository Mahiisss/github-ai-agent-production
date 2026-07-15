"""
Centralized logging for the whole system.
Every agent and tool uses this so logs are consistent and traceable.

Production features:
  - Console output (always)
  - Rotating file logs in logs/ (5 MB x 5 files) — survives restarts
  - Same format everywhere: time | level | module | message
"""
import os
import logging
from logging.handlers import RotatingFileHandler

_FORMAT = "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"
_DATEFMT = "%H:%M:%S"

_file_handler = None
_file_handler_ready = False


def _get_file_handler():
    """Create the shared rotating file handler once (lazy, safe)."""
    global _file_handler, _file_handler_ready
    if _file_handler_ready:
        return _file_handler

    _file_handler_ready = True
    try:
        # Import here to avoid circular import at module load
        from config import config
        if not config.LOG_TO_FILE:
            return None
        os.makedirs(config.LOG_DIR, exist_ok=True)
        handler = RotatingFileHandler(
            os.path.join(config.LOG_DIR, "agent.log"),
            maxBytes=config.LOG_MAX_BYTES,
            backupCount=config.LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter(_FORMAT, datefmt=_DATEFMT))
        _file_handler = handler
    except Exception:
        # File logging must never break the app — console still works
        _file_handler = None
    return _file_handler


def get_logger(name: str) -> logging.Logger:
    """Get a logger with console + rotating-file output."""
    logger = logging.getLogger(name)

    if not logger.handlers:
        logger.setLevel(logging.INFO)

        console = logging.StreamHandler()
        console.setFormatter(logging.Formatter(_FORMAT, datefmt=_DATEFMT))
        logger.addHandler(console)

        fh = _get_file_handler()
        if fh is not None:
            logger.addHandler(fh)

        logger.propagate = False

    return logger
