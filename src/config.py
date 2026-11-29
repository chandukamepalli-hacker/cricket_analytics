"""Central configuration for the Cricket Analytics ETL pipeline.

Every tunable value comes from environment variables (loaded from ``.env`` at
the project root) so that no secret and no environment-specific setting is
hard-coded in the source tree.  Nothing in this module ever logs or returns a
raw credential: :meth:`Settings.describe` is the only supported way to show the
configuration, and it masks the API key and the database password.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote_plus

from dotenv import load_dotenv

# --------------------------------------------------------------------------- #
# Project paths
# --------------------------------------------------------------------------- #
PROJECT_ROOT: Path = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env")


# --------------------------------------------------------------------------- #
# Typed environment helpers
# --------------------------------------------------------------------------- #
def _env_str(name: str, default: Optional[str] = None) -> Optional[str]:
    """Return a stripped string from the environment, or *default* if blank."""
    raw = os.getenv(name)
    if raw is None:
        return default
    raw = raw.strip()
    return raw or default


def _env_int(name: str, default: int) -> int:
    raw = _env_str(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as exc:  # pragma: no cover - misconfiguration path
        raise ValueError(f"Environment variable {name} must be an integer, got {raw!r}") from exc


def _env_float(name: str, default: float) -> float:
    raw = _env_str(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError as exc:  # pragma: no cover - misconfiguration path
        raise ValueError(f"Environment variable {name} must be a number, got {raw!r}") from exc


def _env_bool(name: str, default: bool) -> bool:
    raw = _env_str(name)
    if raw is None:
        return default
    return raw.lower() in {"1", "true", "yes", "y", "on"}


def _env_list(name: str) -> tuple[str, ...]:
    raw = _env_str(name)
    if raw is None:
        return ()
    return tuple(part.strip().lower() for part in raw.split(",") if part.strip())


def _mask(secret: Optional[str], keep: int = 8) -> str:
    """Return a log-safe fingerprint of a secret."""
    if not secret:
        return "<not set>"
    if len(secret) <= keep:
        return "*" * len(secret)
    return f"{secret[:keep]}...{len(secret) - keep} chars hidden"


def _mask_password(value: Optional[str], keep: int = 2) -> str:
    """Password fingerprint: at most two leading characters, then stars."""
    if not value:
        return "<not set>"
    if len(value) <= keep:
        return "*" * len(value)
    return f"{value[:keep]}{'*' * max(3, len(value) - keep)}"


def _mask_database_url(url: Optional[str]) -> str:
    """Hide the password inside a SQLAlchemy URL."""
    if not url:
        return "<not set>"
    if "@" not in url or "//" not in url:
        return url
    scheme, rest = url.split("//", 1)
    credentials, host = rest.split("@", 1)
    user = credentials.split(":", 1)[0]
    return f"{scheme}//{user}:***@{host}"


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Settings:
    """Immutable snapshot of the pipeline configuration."""

    # --- credentials ------------------------------------------------------- #
    api_key: Optional[str] = None
    base_url: str = "https://api.cricketdatabase.com/v1"

    # --- extraction scope -------------------------------------------------- #
    data_source: str = "api"          # "api" | "sample"
    formats: tuple[str, ...] = ("t20i", "odi", "t20")
    competition: Optional[str] = None
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    lookback_days: int = 30
    coverage: Optional[str] = None
    max_matches: int = 12
    max_api_calls: int = 40
    requests_per_minute: int = 10
    use_cache: bool = True
    request_timeout: int = 30
    max_retries: int = 4
    retry_backoff_seconds: float = 2.0

    # --- database (pgAdmin / local PostgreSQL) ----------------------------- #
    # These five values are exactly what you type into pgAdmin's
    # "Register > Server" dialog.  They come from .env and can be edited by hand
    # at any time; nothing is hard-coded in the source.
    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = "cricket_analytics"
    db_user: str = "postgres"
    db_password: Optional[str] = None
    db_sslmode: Optional[str] = None
    # A full SQLAlchemy URL, if set, wins over the five fields above.
    database_url_override: Optional[str] = None

    # --- behaviour --------------------------------------------------------- #
    log_level: str = "INFO"

    # --- paths (never secret) ---------------------------------------------- #
    project_root: Path = PROJECT_ROOT
    raw_dir: Path = PROJECT_ROOT / "data" / "raw"
    processed_dir: Path = PROJECT_ROOT / "data" / "processed"
    sample_file: Path = PROJECT_ROOT / "data" / "raw" / "sample" / "raw_cricket_data.json"
    cache_dir: Path = PROJECT_ROOT / "data" / "raw" / "api_cache"
    sql_dir: Path = PROJECT_ROOT / "sql"
    logs_dir: Path = PROJECT_ROOT / "logs"
    viz_dir: Path = PROJECT_ROOT / "visualizations"
    extras: dict = field(default_factory=dict, repr=False)

    # -- derived values ----------------------------------------------------- #
    @property
    def raw_file(self) -> Path:
        """Where the preserved raw API payload is written."""
        return self.raw_dir / "raw_cricket_data.json"

    @property
    def database_url(self) -> str:
        """SQLAlchemy URL for the pipeline.

        ``DATABASE_URL`` (if present in ``.env``) wins; otherwise the URL is built
        from the five editable fields, with the password URL-encoded so that
        characters such as ``@``, ``#`` or ``/`` cannot break the URL.
        """
        if self.database_url_override:
            return self.database_url_override
        credentials = quote_plus(self.db_user)
        if self.db_password:
            credentials += f":{quote_plus(self.db_password)}"

        if self.db_host.startswith("/"):
            # Unix-socket connection (Homebrew/Linux default): the directory goes
            # in the query string, the port is irrelevant.
            url = f"postgresql+psycopg2://{credentials}@/{self.db_name}?host={quote_plus(self.db_host)}"
            if self.db_sslmode:
                url += f"&sslmode={quote_plus(self.db_sslmode)}"
            return url

        url = f"postgresql+psycopg2://{credentials}@{self.db_host}:{self.db_port}/{self.db_name}"
        if self.db_sslmode:
            url += f"?sslmode={quote_plus(self.db_sslmode)}"
        return url

    @property
    def db_config(self) -> dict[str, Any]:
        """The ``psycopg2.connect(**db_config)`` dictionary.

        Same shape as the dict you may have seen in other student projects, but
        built from ``.env`` instead of being hard-coded::

            {'host': 'localhost', 'port': 5432, 'dbname': 'cricket_analytics',
             'user': 'postgres', 'password': '...'}

        ``password`` is omitted when it is not set, so psycopg2 falls back to
        ``PGPASSWORD`` or ``~/.pgpass`` exactly as it normally would.
        """
        config: dict[str, Any] = {
            "host": self.db_host,
            "port": self.db_port,
            "dbname": self.db_name,
            "user": self.db_user,
        }
        if self.db_password:
            config["password"] = self.db_password
        if self.db_sslmode:
            config["sslmode"] = self.db_sslmode
        return config

    @property
    def db_config_maintenance(self) -> dict[str, Any]:
        """Same connection, pointed at the ``postgres`` maintenance database.

        Needed to run ``CREATE DATABASE`` before the target database exists.
        """
        config = dict(self.db_config)
        config["dbname"] = "postgres"
        return config

    @property
    def schema_file(self) -> Path:
        return self.sql_dir / "schema.sql"

    @property
    def business_queries_file(self) -> Path:
        return self.sql_dir / "business_queries.sql"

    @property
    def resolved_date_range(self) -> tuple[str, str]:
        """Return the (from, to) window used for extraction.

        Explicit ``DATE_FROM``/``DATE_TO`` win.  Otherwise the window is the
        last ``LOOKBACK_DAYS`` days ending today - which is exactly what the
        free API plan exposes.
        """
        today = date.today()
        start = date.fromisoformat(self.date_from) if self.date_from else today - timedelta(days=self.lookback_days)
        end = date.fromisoformat(self.date_to) if self.date_to else today
        if start > end:
            raise ValueError(f"DATE_FROM ({start}) is after DATE_TO ({end})")
        return start.isoformat(), end.isoformat()

    def api_query_params(self) -> dict[str, object]:
        """Build the ``/matches`` query string from the configured scope."""
        start, end = self.resolved_date_range
        params: dict[str, object] = {
            "from": start,
            "to": end,
            "limit": min(100, max(1, self.max_matches)),
            "page": 1,
        }
        if self.formats:
            # The API takes ONE format per call, so the client loops over this tuple.
            params["format"] = list(self.formats)
        if self.competition:
            params["competition"] = self.competition
        if self.coverage:
            params["coverage"] = self.coverage
        return params

    def ensure_directories(self) -> None:
        for path in (
            self.raw_dir,
            self.processed_dir,
            self.cache_dir,
            self.logs_dir,
            self.viz_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)

    def describe(self) -> dict[str, str]:
        """Configuration summary that is safe to write into logs."""
        start, end = self.resolved_date_range
        return {
            "data_source": self.data_source,
            "api_key": _mask(self.api_key),
            "base_url": self.base_url,
            "formats": ",".join(self.formats) or "<all>",
            "competition": self.competition or "<all>",
            "date_window": f"{start} -> {end}",
            "coverage": self.coverage or "<all>",
            "max_matches": str(self.max_matches),
            "max_api_calls": str(self.max_api_calls),
            "requests_per_minute": str(self.requests_per_minute),
            "use_cache": str(self.use_cache),
            "db_host": self.db_host,
            "db_port": str(self.db_port),
            "db_name": self.db_name,
            "db_user": self.db_user,
            "db_password": _mask_password(self.db_password),
            "database_url": _mask_database_url(self.database_url),
        }

    # -- construction ------------------------------------------------------- #
    @classmethod
    def from_env(cls, require_api_key: bool = True, **overrides: object) -> "Settings":
        """Build settings from ``.env``/environment, applying CLI overrides.

        ``require_api_key=False`` is used by the database tools, which must work
        even when no API key has been configured yet.
        """
        api_key = _env_str("CRICKET_API_KEY") or _env_str("CDB_API_KEY")
        values: dict[str, object] = dict(
            api_key=api_key,
            base_url=_env_str("CRICKET_API_BASE_URL", "https://api.cricketdatabase.com/v1").rstrip("/"),
            data_source=(_env_str("DATA_SOURCE", "api") or "api").lower(),
            formats=_env_list("MATCH_FORMAT") or ("t20i", "odi", "t20"),
            competition=_env_str("COMPETITION"),
            date_from=_env_str("DATE_FROM"),
            date_to=_env_str("DATE_TO"),
            lookback_days=_env_int("LOOKBACK_DAYS", 30),
            coverage=_env_str("COVERAGE"),
            max_matches=_env_int("MAX_MATCHES", 12),
            max_api_calls=_env_int("MAX_API_CALLS", 40),
            requests_per_minute=_env_int("REQUESTS_PER_MINUTE", 10),
            use_cache=_env_bool("USE_CACHE", True),
            request_timeout=_env_int("REQUEST_TIMEOUT", 30),
            max_retries=_env_int("MAX_RETRIES", 4),
            retry_backoff_seconds=_env_float("RETRY_BACKOFF_SECONDS", 2.0),
            db_host=_env_str("DB_HOST", "localhost") or "localhost",
            db_port=_env_int("DB_PORT", 5432),
            db_name=_env_str("DB_NAME", "cricket_analytics") or "cricket_analytics",
            db_user=_env_str("DB_USER", "postgres") or "postgres",
            db_password=_env_str("DB_PASSWORD"),
            db_sslmode=_env_str("DB_SSLMODE"),
            database_url_override=_env_str("DATABASE_URL"),
            log_level=(_env_str("LOG_LEVEL", "INFO") or "INFO").upper(),
        )
        values.update({k: v for k, v in overrides.items() if v is not None})

        settings = cls(**values)  # type: ignore[arg-type]
        if settings.data_source not in {"api", "sample"}:
            raise ValueError(f"DATA_SOURCE must be 'api' or 'sample', got {settings.data_source!r}")
        if require_api_key and settings.data_source == "api" and not settings.api_key:
            raise ValueError(
                "CRICKET_API_KEY is not set. Copy .env.example to .env and add your key, "
                "or run the pipeline offline with --source sample."
            )
        return settings


def get_settings(require_api_key: bool = True, **overrides: object) -> Settings:
    """Public helper used by the pipeline, tests and notebooks."""
    return Settings.from_env(require_api_key=require_api_key, **overrides)
