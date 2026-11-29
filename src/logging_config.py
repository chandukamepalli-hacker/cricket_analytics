"""Shared logging configuration.

The pipeline writes one timestamped log file per run into ``logs/`` and mirrors
the same messages to the console.  Credentials are never passed to the logger;
:func:`src.config.Settings.describe` produces the only configuration dump and it
masks secrets.
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime
from pathlib import Path

_LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)-22s | %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

# Module-level guard so repeated calls (notebooks, tests) do not duplicate handlers.
_CONFIGURED = False


def setup_logging(
    logs_dir: Path,
    level: str = "INFO",
    log_name: str | None = None,
    console: bool = True,
) -> tuple[logging.Logger, Path]:
    """Configure root logging and return ``(logger, log_file_path)``.

    Parameters
    ----------
    logs_dir:
        Directory that receives the ``.log`` file (created if missing).
    level:
        Logging level name, e.g. ``"INFO"`` or ``"DEBUG"``.
    log_name:
        Optional explicit file stem.  Defaults to ``pipeline_<timestamp>``.
    console:
        Also emit records to stdout.
    """
    global _CONFIGURED

    logs_dir.mkdir(parents=True, exist_ok=True)
    stem = log_name or f"pipeline_{datetime.now():%Y%m%d_%H%M%S}"
    log_file = logs_dir / f"{stem}.log"

    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    if not _CONFIGURED:
        formatter = logging.Formatter(_LOG_FORMAT, datefmt=_DATE_FORMAT)

        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)

        if console:
            stream_handler = logging.StreamHandler(sys.stdout)
            stream_handler.setFormatter(formatter)
            root.addHandler(stream_handler)

        # Third-party libraries are noisy at DEBUG level.
        logging.getLogger("urllib3").setLevel(logging.WARNING)
        logging.getLogger("matplotlib").setLevel(logging.WARNING)
        _CONFIGURED = True
    else:  # pragma: no cover - second call inside the same process
        logging.getLogger(__name__).debug("Logging already configured; reusing handlers.")

    logger = logging.getLogger("cricket_etl")
    logger.debug("Log file: %s", log_file)
    return logger, log_file


def reset_logging() -> None:
    """Remove handlers - used by tests to keep output clean."""
    global _CONFIGURED
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
    _CONFIGURED = False
