"""Set up (or repair) the PostgreSQL connection the pipeline uses - pgAdmin friendly.

What it does, in order
----------------------
1. Reads the connection details from ``.env`` (``DB_HOST``, ``DB_PORT``,
   ``DB_NAME``, ``DB_USER``, ``DB_PASSWORD``).
2. Tests the connection and explains any problem in plain English.
3. Creates the database if it does not exist yet.
4. Applies ``sql/schema.sql`` (all tables, keys, constraints, indexes).
5. Prints the exact values to type into pgAdmin, and writes ``servers.json`` so
   pgAdmin can import the server in one click.

Usage
-----
    python scripts/setup_database.py             # check + create + schema + pgAdmin file
    python scripts/setup_database.py --check     # test the connection only
    python scripts/setup_database.py --ask       # type your credentials, save them to .env
    python scripts/setup_database.py --pgadmin   # only regenerate servers.json

Nothing here deletes data.  Re-running it is safe: the schema uses
``CREATE TABLE IF NOT EXISTS`` and no table is dropped.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.config import Settings, get_settings  # noqa: E402
from src.db_setup import (  # noqa: E402
    apply_schema,
    check_connection,
    connection_lines,
    ensure_database,
    ensure_env_file,
    table_summary,
    upsert_env_file,
    write_pgadmin_config,
)
from src.logging_config import setup_logging  # noqa: E402

BANNER = "=" * 70


def _ask_for_credentials(settings: Settings) -> Settings:
    """Prompt for the five connection values and write them into .env."""
    print(BANNER)
    print(" PostgreSQL credentials (press Enter to keep the value in brackets)")
    print(" These are the same values you use in pgAdmin > Register > Server.")
    print(BANNER)

    host = input(f" Host [{settings.db_host}]: ").strip() or settings.db_host
    port_raw = input(f" Port [{settings.db_port}]: ").strip()
    port = int(port_raw) if port_raw.isdigit() else settings.db_port
    name = input(f" Database name [{settings.db_name}]: ").strip() or settings.db_name
    user = input(f" Username [{settings.db_user}]: ").strip() or settings.db_user
    password = getpass.getpass(" Password (hidden, blank = keep the current one): ")

    values = {
        "DB_HOST": "localhost",
        "DB_PORT":"5432",
        "DB_NAME": "cricket_analytics",
        "DB_USER": "postgres",
        "DB_SSLMODE":"",
    }
    if password:
        values["DB_PASSWORD"] = "vsshbg@18"

    env_path = ensure_env_file(settings)
    upsert_env_file(env_path, values)
    print(f"\nSaved to {env_path} (it is git-ignored - your password is not committed).")

    # Reload .env so the rest of this run uses the new values.
    from dotenv import load_dotenv

    load_dotenv(env_path, override=True)
    return get_settings(require_api_key=False)


def _report(status, settings: Settings) -> None:
    print()
    print(BANNER)
    print(" 1. Connection")
    print(BANNER)
    for line in status.lines():
        print(f"  {line}")
    if status.ok:
        for line in connection_lines(settings):
            print(f"  {line}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python scripts/setup_database.py",
        description="Create/verify the PostgreSQL database used by the pipeline and prepare a pgAdmin connection.",
    )
    parser.add_argument("--check", action="store_true", help="test the connection and exit (changes nothing)")
    parser.add_argument("--ask", action="store_true", help="prompt for host/port/database/user/password and save them to .env")
    parser.add_argument("--pgadmin", action="store_true", help="only (re)generate servers.json for pgAdmin")
    parser.add_argument("--no-pgadmin", action="store_true", help="do not write servers.json")
    parser.add_argument("--quiet", action="store_true", help="less logging")
    args = parser.parse_args(argv)

    try:
        # The database tools must work even before an API key is configured.
        settings = get_settings(require_api_key=False)
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    settings.ensure_directories()
    logger, _ = setup_logging(
        settings.logs_dir,
        "WARNING" if args.quiet else "INFO",
        log_name="setup_database",
    )

    if args.ask:
        settings = _ask_for_credentials(settings)

    if args.pgadmin:
        path = write_pgadmin_config(settings)
        print(f"pgAdmin server file written to {path}")
        print("In pgAdmin: File > Import Servers, choose this file, then enter the password when asked.")
        return 0

    # ---- 1. connection --------------------------------------------------- #
    status = check_connection(settings)
    _report(status, settings)

    if args.check:
        return 0 if status.ok else 1

    if not status.ok and status.database_exists is False:
        print()
        print(BANNER)
        print(" 2. Create database")
        print(BANNER)
        created, message = ensure_database(settings)
        print(f"  {message}")
        status = check_connection(settings)
        _report(status, settings)

    if not status.ok:
        print()
        print("  Setup stopped: fix the problem above, then run this script again.")
        return 1

    # ---- 3. schema ------------------------------------------------------- #
    print()
    print(BANNER)
    print(" 3. Apply schema (sql/schema.sql)")
    print(BANNER)
    try:
        statements = apply_schema(settings, logger=logger)
    except Exception as exc:  # noqa: BLE001
        print(f"  Schema creation failed: {str(exc).splitlines()[0]}")
        print("  -> Check that your user may create tables in this database.")
        return 1
    print(f"  {statements} statements executed (CREATE TABLE IF NOT EXISTS - safe to re-run).")

    counts = table_summary(settings)
    print("  Tables now in the database:")
    for table, rows in counts.items():
        state = "missing" if rows < 0 else f"{rows} rows"
        print(f"    {table:<22} {state}")

    # ---- 4. pgAdmin ------------------------------------------------------ #
    if not args.no_pgadmin:
        print()
        print(BANNER)
        print(" 4. pgAdmin")
        print(BANNER)
        path = write_pgadmin_config(settings)
        print(f"  Server file : {path}")
        print("  In pgAdmin : File > Import Servers > choose that file > enter the password once.")
        print("  Or register manually with the values printed in step 1.")

    print()
    print(BANNER)
    print(" Next steps")
    print(BANNER)
    print("  python -m src.pipeline --source sample --run-queries   # load demo data + run the 12 queries")
    print("  python -m src.pipeline                                # live API -> PostgreSQL")
    print("  In pgAdmin: Databases > cricket_analytics > Schemas > public > Tables")
    print("  Then open sql/business_queries.sql in the Query Tool (F5 to run).")
    print(BANNER)
    return 0


if __name__ == "__main__":
    sys.exit(main())
