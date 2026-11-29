"""PostgreSQL / pgAdmin connection helpers.

The pipeline talks to a normal local PostgreSQL server - the same one pgAdmin is
pointed at.  This module makes that connection easy to set up, easy to check and
easy to change:

* :func:`check_connection` - is the server reachable, does the database exist, is
  the password right?  Returns a plain-English answer plus the fix.
* :func:`ensure_database` - ``CREATE DATABASE`` if the target database is missing.
* :func:`apply_schema` - run ``sql/schema.sql`` against that database.
* :func:`pgadmin_server_config` / :func:`write_pgadmin_config` - emit a
  ``servers.json`` you can import into pgAdmin in one click.
* :func:`upsert_env_file` - write credentials into ``.env`` for you (used by
  ``scripts/setup_database.py --ask``) while keeping every other line intact.

Credentials always come from ``.env`` (``DB_HOST``, ``DB_PORT``, ``DB_NAME``,
``DB_USER``, ``DB_PASSWORD``) or a full ``DATABASE_URL``.  Nothing is hard-coded
and no password is ever printed in full or written into a shareable file.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

from .config import Settings

LOGGER_NAME = "cricket_etl.dbsetup"

#: The database every PostgreSQL install ships with - used for ``CREATE DATABASE``.
MAINTENANCE_DB = "postgres"


# --------------------------------------------------------------------------- #
# Result containers
# --------------------------------------------------------------------------- #
@dataclass
class ConnectionStatus:
    """Outcome of a connection attempt, in words a human can act on."""

    ok: bool
    server_version: Optional[str] = None
    database_exists: Optional[bool] = None
    message: str = ""
    hint: str = ""

    def lines(self) -> list[str]:
        out = [self.message]
        if self.hint:
            out.append(f"  -> {self.hint}")
        return out


# --------------------------------------------------------------------------- #
# Error diagnosis
# --------------------------------------------------------------------------- #
def diagnose_error(error: BaseException, settings: Settings) -> tuple[str, str]:
    """Turn a driver exception into ``(what went wrong, how to fix it)``.

    Covers the five failures a pgAdmin user actually hits: server down, wrong
    port/host, wrong password, wrong user, database not created yet.
    """
    raw = str(error).strip().splitlines()[0] if str(error).strip() else error.__class__.__name__
    lowered = raw.lower()
    pgcode = getattr(error, "pgcode", None) or getattr(getattr(error, "orig", None), "pgcode", None)

    if "password authentication failed" in lowered:
        return (
            f"Password authentication failed for user '{settings.db_user}'.",
            "The password in .env (DB_PASSWORD) does not match the one you set for this "
            "PostgreSQL user in pgAdmin. Update DB_PASSWORD, or run "
            "'python scripts/setup_database.py --ask'.",
        )
    if "role" in lowered and "does not exist" in lowered:
        return (
            f"The PostgreSQL role '{settings.db_user}' does not exist.",
            "Check DB_USER in .env - on a default Windows/macOS install it is 'postgres'. "
            "You can see the real role name in pgAdmin under Login/Group Roles.",
        )
    if "database" in lowered and "does not exist" in lowered:
        return (
            f"The database '{settings.db_name}' does not exist yet.",
            "Run 'python scripts/setup_database.py' - it creates the database and the schema "
            "for you. Or create it in pgAdmin: right-click Databases > Create > Database.",
        )
    if "connection refused" in lowered or "could not connect to server" in lowered or "no such file" in lowered:
        return (
            f"No PostgreSQL server answered at {settings.db_host}:{settings.db_port}.",
            "Start the PostgreSQL service (Windows: Services > postgresql-x64-16; "
            "macOS: Postgres.app or 'brew services start postgresql'). Then check DB_HOST/DB_PORT.",
        )
    if "timeout" in lowered:
        return (
            f"The connection to {settings.db_host}:{settings.db_port} timed out.",
            "DB_HOST is probably wrong, or a firewall is blocking the port. For a local server "
            "use 'localhost'.",
        )
    if "too many clients" in lowered:
        return ("The server has no free connection slots.", "Close some pgAdmin query tabs and retry.")
    if pgcode == "3D000":
        return (
            f"The database '{settings.db_name}' does not exist yet.",
            "Run 'python scripts/setup_database.py' to create it.",
        )
    if pgcode == "28P01":
        return (
            "Password authentication failed.",
            "Update DB_PASSWORD in .env (or run 'python scripts/setup_database.py --ask').",
        )
    return (f"Could not connect: {raw}", "Run 'python scripts/setup_database.py --check' for a diagnosis.")


# --------------------------------------------------------------------------- #
# Connection
# --------------------------------------------------------------------------- #
def _connect(config: Mapping[str, Any]):
    """Open a psycopg2 connection from a ``db_config`` dict."""
    import psycopg2  # imported lazily so the rest of the package works without it

    return psycopg2.connect(**dict(config))


def check_connection(settings: Settings, connect=_connect) -> ConnectionStatus:
    """Test the configured connection without changing anything.

    Tries the target database first.  If that database does not exist, it falls
    back to the ``postgres`` maintenance database so the report can say
    "server is fine, the database is missing" instead of a generic failure.
    """
    try:
        connection = connect(settings.db_config)
    except Exception as exc:  # noqa: BLE001 - every failure is reported, none raised
        message, hint = diagnose_error(exc, settings)
        if "does not exist" in message and "database" in message.lower():
            maintenance = _probe_maintenance(settings, connect)
            if maintenance is not None:
                return ConnectionStatus(
                    ok=False,
                    server_version=maintenance,
                    database_exists=False,
                    message=f"Server is reachable ({maintenance}) but the database "
                            f"'{settings.db_name}' does not exist.",
                    hint="Run 'python scripts/setup_database.py' to create it and apply the schema.",
                )
        return ConnectionStatus(ok=False, message=message, hint=hint)

    try:
        with connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT version()")
                version = str(cursor.fetchone()[0])
        return ConnectionStatus(
            ok=True,
            server_version=version.split(" on ")[0],
            database_exists=True,
            message=f"Connected to '{settings.db_name}' as '{settings.db_user}' "
                    f"({version.split(' on ')[0]}).",
        )
    finally:
        connection.close()


def _probe_maintenance(settings: Settings, connect) -> Optional[str]:
    """Return the server version if the maintenance database is reachable."""
    try:
        connection = connect(settings.db_config_maintenance)
    except Exception:  # noqa: BLE001
        return None
    try:
        with connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT version()")
                return str(cursor.fetchone()[0]).split(" on ")[0]
    finally:
        connection.close()


def ensure_database(settings: Settings, connect=_connect) -> tuple[bool, str]:
    """Create the target database if it is missing.  Returns ``(created, message)``.

    ``CREATE DATABASE`` cannot run inside a transaction, so the maintenance
    connection is used with autocommit - exactly like running it in pgAdmin's
    Query Tool.
    """
    try:
        connection = connect(settings.db_config)
    except Exception as exc:  # noqa: BLE001
        message, hint = diagnose_error(exc, settings)
        if "does not exist" not in message or "database" not in message.lower():
            raise RuntimeError(f"{message} {hint}".strip()) from exc
    else:
        connection.close()
        return False, f"Database '{settings.db_name}' already exists."

    from psycopg2 import sql  # type: ignore

    connection = connect(settings.db_config_maintenance)
    try:
        connection.autocommit = True
        with connection.cursor() as cursor:
            cursor.execute(
                sql.SQL("CREATE DATABASE {}").format(sql.Identifier(settings.db_name))
            )
    finally:
        connection.close()
    return True, f"Created database '{settings.db_name}'."


def apply_schema(settings: Settings, logger=None) -> int:
    """Run ``sql/schema.sql`` against the configured database."""
    from .load import create_schema, get_engine

    engine = get_engine(settings.database_url)
    try:
        return create_schema(engine, settings.schema_file, logger=logger)
    finally:
        engine.dispose()


def table_summary(settings: Settings) -> dict[str, int]:
    """Row count per table in the target database (empty dict if unreadable)."""
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    from .load import get_engine

    tables = [
        "teams", "players", "matches", "match_innings",
        "batting_performance", "bowling_performance", "pipeline_runs", "load_audit",
    ]
    engine = get_engine(settings.database_url)
    counts: dict[str, int] = {}
    try:
        with engine.connect() as connection:
            for table in tables:
                try:
                    counts[table] = int(connection.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar_one())
                except SQLAlchemyError:
                    counts[table] = -1  # table missing
    finally:
        engine.dispose()
    return counts


# --------------------------------------------------------------------------- #
# pgAdmin
# --------------------------------------------------------------------------- #
def pgadmin_server_config(settings: Settings, group: str = "Servers") -> dict[str, Any]:
    """Build a pgAdmin ``servers.json`` document for this connection.

    pgAdmin imports this file (File > Import Servers) and fills in the Register
    dialog for you.  **No password is written to the file** - pgAdmin asks for it
    the first time you connect and then stores it encrypted in its own storage,
    which is exactly the behaviour you want from a shareable JSON file.
    """
    return {
        "Servers": {
            "1": {
                "Name": f"Cricket Analytics ({settings.db_host})",
                "Group": group,
                "Host": settings.db_host,
                "Port": int(settings.db_port),
                "MaintenanceDB": MAINTENANCE_DB,
                "Username": settings.db_user,
                "SSLMode": settings.db_sslmode or "prefer",
                "Comment": (
                    "Imported from the Cricket Analytics ETL project. "
                    f"Database: {settings.db_name}. pgAdmin will ask for the password on first connect."
                ),
            }
        }
    }


def write_pgadmin_config(settings: Settings, path: Optional[Path] = None) -> Path:
    """Write ``servers.json`` (default: project root) for one-click pgAdmin import."""
    target = Path(path) if path else settings.project_root / "servers.json"
    target.write_text(json.dumps(pgadmin_server_config(settings), indent=2), encoding="utf-8")
    return target


# --------------------------------------------------------------------------- #
# .env editing
# --------------------------------------------------------------------------- #
_ENV_KEYS = ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD", "DB_SSLMODE")


def upsert_env_file(path: Path, values: Mapping[str, str]) -> Path:
    """Write/replace ``KEY=value`` lines in ``.env``, keeping everything else.

    Comments, ordering and unrelated keys (the API key, the extraction scope) are
    preserved, so the file stays readable and hand-editable.
    """
    path = Path(path)
    existing: list[str] = []
    if path.exists():
        existing = path.read_text(encoding="utf-8").splitlines()

    def matches(line: str, key: str) -> bool:
        return re.match(rf"^\s*{re.escape(key)}\s*=", line) is not None

    lines: list[str] = []
    written: set[str] = set()
    for line in existing:
        key = next((k for k in values if matches(line, k)), None)
        if key is None:
            lines.append(line)
            continue
        if key in written:  # drop accidental duplicates
            continue
        lines.append(f"{key}={values[key]}")
        written.add(key)

    missing = [key for key in values if key not in written]
    if missing:
        if lines and lines[-1].strip():
            lines.append("")
        if not any("PostgreSQL" in line for line in lines):
            lines.append("# --- PostgreSQL (pgAdmin) -------------------------------------------")
        for key in missing:
            lines.append(f"{key}={values[key]}")

    path.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")
    return path


def env_template_path(settings: Settings) -> Path:
    return settings.project_root / ".env.example"


def ensure_env_file(settings: Settings) -> Path:
    """Create ``.env`` from ``.env.example`` when it does not exist yet."""
    target = settings.project_root / ".env"
    if target.exists():
        return target
    template = env_template_path(settings)
    if template.exists():
        target.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
    else:  # pragma: no cover - .env.example always ships with the project
        target.write_text("# Created by scripts/setup_database.py --ask\n", encoding="utf-8")
    return target


def mask_secret(value: Optional[str], keep: int = 2) -> str:
    """Show a password fingerprint that is useless to anyone else."""
    if not value:
        return "<not set>"
    if len(value) <= keep:
        return "*" * len(value)
    return f"{value[:keep]}{'*' * max(3, len(value) - keep)}"


def connection_lines(settings: Settings) -> list[str]:
    """The values to type into pgAdmin, ready to print."""
    config = settings.db_config
    return [
        f"Host            : {settings.db_host}",
        f"Port            : {settings.db_port}",
        f"Maintenance DB  : {MAINTENANCE_DB}",
        f"Database        : {settings.db_name}",
        f"Username        : {settings.db_user}",
        f"Password        : {mask_secret(settings.db_password)}  (see .env: DB_PASSWORD)",
        f"Driver config   : { {k: (mask_secret(v) if k == 'password' else v) for k, v in config.items()} }",
    ]


def env_keys() -> tuple[str, ...]:
    """The credential keys this module manages in ``.env``."""
    return _ENV_KEYS
