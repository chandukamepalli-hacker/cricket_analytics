"""Loading stage - idempotent load of the clean tables into PostgreSQL.

Why UPSERT instead of INSERT
----------------------------
The assignment requires a rerun of the pipeline to be safe.  Every table has a
natural key (the API address, or ``match_id + innings_number (+ player_id)``) and
the loader uses ``INSERT ... ON CONFLICT (...) DO UPDATE``.  Running the pipeline
twice therefore updates the same rows instead of appending duplicates, and the
row counts stay stable - which the loader verifies and logs.

Everything runs inside one transaction: if any table fails, nothing is committed,
so the warehouse is never left half-loaded.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

import numpy as np
import pandas as pd
from sqlalchemy import MetaData, Table, create_engine, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

LOGGER_NAME = "cricket_etl.load"


class LoadError(RuntimeError):
    """Raised when the database stage cannot complete."""


# --------------------------------------------------------------------------- #
# Result container
# --------------------------------------------------------------------------- #
@dataclass
class LoadStats:
    run_id: str = ""
    tables: dict[str, int] = field(default_factory=dict)
    schema_created: bool = False
    verified: dict[str, int] = field(default_factory=dict)
    duration_seconds: float = 0.0
    dry_run: bool = False

    @property
    def total_rows(self) -> int:
        return sum(self.tables.values())

    def summary(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "schema_created": self.schema_created,
            "rows_loaded": self.tables,
            "rows_in_database": self.verified,
            "total_rows": self.total_rows,
            "duration_seconds": round(self.duration_seconds, 2),
            "dry_run": self.dry_run,
        }


# --------------------------------------------------------------------------- #
# Column contract: exactly what the loader writes, in dependency order
# --------------------------------------------------------------------------- #
COLUMN_SETS: dict[str, list[str]] = {
    "teams": ["team_address", "team_name", "country"],
    "players": ["player_address", "player_name", "batting_style", "bowling_style"],
    "matches": [
        "match_key", "match_date", "competition", "season", "format", "gender", "coverage",
        "venue", "venue_city", "team1_address", "team2_address", "toss_winner_name",
        "toss_decision", "winner_name", "status", "result_text", "margin_runs", "margin_wickets",
        "margin_type",
    ],
    "match_innings": [
        "match_key", "innings_number", "batting_team_address", "bowling_team_address",
        "total_runs", "total_wickets", "total_balls", "overs_display", "extras", "run_rate",
        "is_super_over",
    ],
    "batting_performance": [
        "match_key", "innings_number", "player_address", "team_address", "batting_position",
        "runs", "balls_faced", "fours", "sixes", "dismissal", "is_not_out", "strike_rate",
        "boundary_runs", "boundary_pct", "is_super_over",
    ],
    "bowling_performance": [
        "match_key", "innings_number", "player_address", "team_address", "balls_bowled",
        "overs_display", "maidens", "runs_conceded", "wickets", "economy",
        "bowling_strike_rate", "bowling_average", "is_super_over",
    ],
}

#: Which processed DataFrame feeds each database table.
FRAME_FOR_TABLE: dict[str, str] = {
    "teams": "teams",
    "players": "players",
    "matches": "matches",
    "match_innings": "innings",
    "batting_performance": "batting",
    "bowling_performance": "bowling",
}

#: Natural key used for the ON CONFLICT clause of each table.
CONFLICT_KEYS: dict[str, list[str]] = {
    "teams": ["team_address"],
    "players": ["player_address"],
    "matches": ["match_key"],
    "match_innings": ["match_id", "innings_number"],
    "batting_performance": ["match_id", "innings_number", "player_id"],
    "bowling_performance": ["match_id", "innings_number", "player_id"],
}


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def get_engine(database_url: str, echo: bool = False) -> Engine:
    """Create a SQLAlchemy engine for PostgreSQL (psycopg2 driver)."""
    if not database_url:
        raise LoadError("DATABASE_URL is not configured - set it in .env.")
    try:
        return create_engine(database_url, echo=echo, pool_pre_ping=True, future=True)
    except SQLAlchemyError as exc:  # pragma: no cover - misconfiguration path
        raise LoadError(f"Could not create a database engine: {exc}") from exc


def split_sql(script: str) -> list[str]:
    """Split a SQL script into statements, ignoring comments and quoted text.

    ``sql/schema.sql`` has no procedural bodies, so a quote-aware split on ``;``
    is enough and keeps the loader free of psycopg2-specific multi-statement
    behaviour.
    """
    statements: list[str] = []
    buffer: list[str] = []
    in_single = False
    in_double = False
    in_line_comment = False
    in_block_comment = False
    index = 0
    while index < len(script):
        char = script[index]
        nxt = script[index + 1] if index + 1 < len(script) else ""
        if in_line_comment:
            if char == "\n":
                in_line_comment = False
                buffer.append(char)
        elif in_block_comment:
            if char == "*" and nxt == "/":
                in_block_comment = False
                index += 1
        elif in_single:
            buffer.append(char)
            if char == "'":
                in_single = False
        elif in_double:
            buffer.append(char)
            if char == '"':
                in_double = False
        elif char == "-" and nxt == "-":
            in_line_comment = True
            index += 1
        elif char == "/" and nxt == "*":
            in_block_comment = True
            index += 1
        elif char == "'":
            in_single = True
            buffer.append(char)
        elif char == '"':
            in_double = True
            buffer.append(char)
        elif char == ";":
            statement = "".join(buffer).strip()
            if statement:
                statements.append(statement)
            buffer = []
        else:
            buffer.append(char)
        index += 1
    tail = "".join(buffer).strip()
    if tail:
        statements.append(tail)
    return statements


def create_schema(engine: Engine, schema_file: Path, logger=None) -> int:
    """Execute ``sql/schema.sql``.  Returns the number of statements run."""
    if not schema_file.exists():
        raise LoadError(f"Schema file not found: {schema_file}")
    statements = split_sql(schema_file.read_text(encoding="utf-8"))
    if logger is not None:
        logger.info("Creating schema from %s (%s statements)", schema_file.name, len(statements))
    try:
        with engine.begin() as connection:
            for statement in statements:
                connection.execute(text(statement))
    except SQLAlchemyError as exc:
        raise LoadError(f"Schema creation failed: {exc}") from exc
    return len(statements)


def _py(value: Any) -> Any:
    """Convert pandas/NumPy scalars into plain Python values for psycopg2."""
    if value is None:
        return None
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return None if np.isnan(value) else float(value)
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, pd.Timestamp):
        return value.date()
    if isinstance(value, float) and np.isnan(value):
        return None
    if isinstance(value, pd.NaT.__class__):
        return None
    return value


def _records(frame: pd.DataFrame, columns: Iterable[str]) -> list[dict[str, Any]]:
    """Return plain-Python row dicts restricted to *columns* (NaN -> NULL)."""
    if frame is None or frame.empty:
        return []
    present = [column for column in columns if column in frame.columns]
    if not present:
        return []
    subset = frame[present].astype(object).where(pd.notna(frame[present]), None)
    return [{key: _py(value) for key, value in row.items()} for row in subset.to_dict("records")]


def _chunks(rows: list[dict[str, Any]], size: int) -> Iterable[list[dict[str, Any]]]:
    for start in range(0, len(rows), size):
        yield rows[start : start + size]


def _upsert(connection, table: Table, rows: list[dict[str, Any]], conflict_columns: list[str], chunk_size: int = 500) -> int:
    """``INSERT ... ON CONFLICT DO UPDATE`` in chunks; returns the row count."""
    if not rows:
        return 0
    update_columns = [
        column.name
        for column in table.columns
        if column.name not in conflict_columns and column.name not in {"created_at", "loaded_at"}
        and column.name in rows[0]
    ]
    written = 0
    for chunk in _chunks(rows, chunk_size):
        statement = pg_insert(table).values(chunk)
        if update_columns:
            statement = statement.on_conflict_do_update(
                index_elements=conflict_columns,
                set_={column: statement.excluded[column] for column in update_columns},
            )
        else:  # pragma: no cover - defensive
            statement = statement.on_conflict_do_nothing(index_elements=conflict_columns)
        connection.execute(statement)
        written += len(chunk)
    return written


def _id_map(connection, table: str, natural_column: str, id_column: str) -> dict[str, int]:
    result = connection.execute(text(f"SELECT {natural_column}, {id_column} FROM {table}"))
    return {row[0]: row[1] for row in result}


# --------------------------------------------------------------------------- #
# Row builders (frames -> database rows with resolved foreign keys)
# --------------------------------------------------------------------------- #
def _build_match_rows(frame: pd.DataFrame, team_ids: Mapping[str, int], team_name_ids: Mapping[str, int], logger) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    skipped = 0
    for record in _records(frame, COLUMN_SETS["matches"]):
        team1 = team_ids.get(record.get("team1_address"))
        team2 = team_ids.get(record.get("team2_address"))
        if team1 is None or team2 is None:
            skipped += 1
            continue
        rows.append(
            {
                "match_key": record["match_key"],
                "match_date": record["match_date"],
                "competition": record.get("competition"),
                "season": record.get("season"),
                "format": record.get("format") or "unknown",
                "gender": record.get("gender"),
                "coverage": record.get("coverage"),
                "venue": record.get("venue"),
                "venue_city": record.get("venue_city"),
                "team1_id": team1,
                "team2_id": team2,
                "toss_winner_id": team_name_ids.get(record.get("toss_winner_name")),
                "toss_decision": record.get("toss_decision"),
                "winner_team_id": team_name_ids.get(record.get("winner_name")),
                "status": record.get("status") or "unknown",
                "result_text": record.get("result_text"),
                "margin_runs": record.get("margin_runs"),
                "margin_wickets": record.get("margin_wickets"),
                "margin_type": record.get("margin_type"),
            }
        )
    if skipped:
        logger.warning("Skipped %s match rows whose team could not be resolved", skipped)
    return rows


def _build_innings_rows(frame: pd.DataFrame, match_ids: Mapping[str, int], team_ids: Mapping[str, int], logger) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    skipped = 0
    for record in _records(frame, COLUMN_SETS["match_innings"]):
        match_id = match_ids.get(record.get("match_key"))
        batting = team_ids.get(record.get("batting_team_address"))
        if match_id is None or batting is None:
            skipped += 1
            continue
        rows.append(
            {
                "match_id": match_id,
                "innings_number": int(record.get("innings_number") or 1),
                "batting_team_id": batting,
                "bowling_team_id": team_ids.get(record.get("bowling_team_address")),
                "total_runs": int(record.get("total_runs") or 0),
                "total_wickets": record.get("total_wickets"),
                "total_balls": record.get("total_balls"),
                "overs_display": record.get("overs_display"),
                "extras": record.get("extras"),
                "run_rate": record.get("run_rate"),
                "is_super_over": bool(record.get("is_super_over") or False),
            }
        )
    if skipped:
        logger.warning("Skipped %s innings rows with an unresolved match or team", skipped)
    return rows


def _build_performance_rows(
    frame: pd.DataFrame,
    table: str,
    match_ids: Mapping[str, int],
    team_ids: Mapping[str, int],
    player_ids: Mapping[str, int],
    logger,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    skipped = 0
    for record in _records(frame, COLUMN_SETS[table]):
        match_id = match_ids.get(record.get("match_key"))
        player_id = player_ids.get(record.get("player_address"))
        team_id = team_ids.get(record.get("team_address"))
        if match_id is None or player_id is None or team_id is None:
            skipped += 1
            continue
        base = {
            "match_id": match_id,
            "innings_number": int(record.get("innings_number") or 1),
            "player_id": player_id,
            "team_id": team_id,
        }
        if table == "batting_performance":
            base.update(
                {
                    "batting_position": record.get("batting_position"),
                    "runs": int(record.get("runs") or 0),
                    "balls_faced": record.get("balls_faced"),
                    "fours": int(record.get("fours") or 0),
                    "sixes": int(record.get("sixes") or 0),
                    "dismissal": record.get("dismissal"),
                    "is_not_out": bool(record.get("is_not_out") or False),
                    "strike_rate": record.get("strike_rate"),
                    "boundary_runs": record.get("boundary_runs"),
                    "boundary_pct": record.get("boundary_pct"),
                    "is_super_over": bool(record.get("is_super_over") or False),
                }
            )
        else:
            base.update(
                {
                    "balls_bowled": int(record.get("balls_bowled") or 0),
                    "overs_display": record.get("overs_display"),
                    "maidens": int(record.get("maidens") or 0),
                    "runs_conceded": int(record.get("runs_conceded") or 0),
                    "wickets": int(record.get("wickets") or 0),
                    "economy": record.get("economy"),
                    "bowling_strike_rate": record.get("bowling_strike_rate"),
                    "bowling_average": record.get("bowling_average"),
                    "is_super_over": bool(record.get("is_super_over") or False),
                }
            )
        rows.append(base)
    if skipped:
        logger.warning("Skipped %s %s rows with an unresolved key", skipped, table)
    return rows


# --------------------------------------------------------------------------- #
# Main entry point
# --------------------------------------------------------------------------- #
def load_all(
    frames: Mapping[str, pd.DataFrame],
    database_url: Optional[str],
    schema_file: Path,
    run_id: str,
    source: str = "api",
    logger=None,
    dry_run: bool = False,
) -> LoadStats:
    """Create the schema and upsert every table in one transaction."""
    import logging

    logger = logger or logging.getLogger(LOGGER_NAME)
    started = time.time()
    stats = LoadStats(run_id=run_id, dry_run=dry_run)

    if dry_run:
        for table, columns in COLUMN_SETS.items():
            frame = frames.get(FRAME_FOR_TABLE[table], pd.DataFrame())
            stats.tables[table] = len(_records(frame, columns))
        stats.duration_seconds = time.time() - started
        logger.info("Dry run: would upsert %s", stats.tables)
        return stats

    engine = get_engine(database_url or "")
    try:
        create_schema(engine, schema_file, logger=logger)
        stats.schema_created = True

        metadata = MetaData()
        tables = {
            name: Table(name, metadata, autoload_with=engine)
            for name in ("teams", "players", "matches", "match_innings", "batting_performance", "bowling_performance", "pipeline_runs", "load_audit")
        }

        with engine.begin() as connection:
            # 1. dimensions ------------------------------------------------- #
            team_rows = [
                {
                    "team_address": record["team_address"],
                    "team_name": record["team_name"],
                    "country": record.get("country"),
                }
                for record in _records(frames.get("teams", pd.DataFrame()), COLUMN_SETS["teams"])
            ]
            stats.tables["teams"] = _upsert(connection, tables["teams"], team_rows, CONFLICT_KEYS["teams"])

            player_rows = [
                {
                    "player_address": record["player_address"],
                    "player_name": record["player_name"],
                    "batting_style": record.get("batting_style"),
                    "bowling_style": record.get("bowling_style"),
                }
                for record in _records(frames.get("players", pd.DataFrame()), COLUMN_SETS["players"])
            ]
            stats.tables["players"] = _upsert(connection, tables["players"], player_rows, CONFLICT_KEYS["players"])

            team_ids = _id_map(connection, "teams", "team_address", "team_id")
            team_name_ids = _id_map(connection, "teams", "team_name", "team_id")
            player_ids = _id_map(connection, "players", "player_address", "player_id")

            # 2. match grain ------------------------------------------------- #
            match_rows = _build_match_rows(frames.get("matches", pd.DataFrame()), team_ids, team_name_ids, logger)
            stats.tables["matches"] = _upsert(connection, tables["matches"], match_rows, CONFLICT_KEYS["matches"])
            match_ids = _id_map(connection, "matches", "match_key", "match_id")

            # 3. innings, then performances (composite FK order matters) ----- #
            innings_rows = _build_innings_rows(frames.get("innings", pd.DataFrame()), match_ids, team_ids, logger)
            stats.tables["match_innings"] = _upsert(connection, tables["match_innings"], innings_rows, CONFLICT_KEYS["match_innings"])

            batting_rows = _build_performance_rows(
                frames.get("batting", pd.DataFrame()), "batting_performance", match_ids, team_ids, player_ids, logger
            )
            stats.tables["batting_performance"] = _upsert(
                connection, tables["batting_performance"], batting_rows, CONFLICT_KEYS["batting_performance"]
            )

            bowling_rows = _build_performance_rows(
                frames.get("bowling", pd.DataFrame()), "bowling_performance", match_ids, team_ids, player_ids, logger
            )
            stats.tables["bowling_performance"] = _upsert(
                connection, tables["bowling_performance"], bowling_rows, CONFLICT_KEYS["bowling_performance"]
            )

            # 4. audit trail -------------------------------------------------- #
            connection.execute(
                pg_insert(tables["pipeline_runs"]).values(
                    run_id=run_id,
                    source=source,
                    started_at=datetime.now(),
                    finished_at=datetime.now(),
                    status="success",
                    matches=stats.tables.get("matches", 0),
                    innings=stats.tables.get("match_innings", 0),
                    batting_rows=stats.tables.get("batting_performance", 0),
                    bowling_rows=stats.tables.get("bowling_performance", 0),
                    note="idempotent upsert load",
                ).on_conflict_do_update(
                    index_elements=["run_id"],
                    set_={"status": "success", "finished_at": datetime.now()},
                )
            )
            audit_rows = [
                {"run_id": run_id, "table_name": table, "rows_loaded": count}
                for table, count in stats.tables.items()
            ]
            if audit_rows:
                connection.execute(pg_insert(tables["load_audit"]).values(audit_rows))

    except SQLAlchemyError as exc:
        raise LoadError(f"Database load failed and was rolled back: {exc}") from exc
    except LoadError:
        raise
    except Exception as exc:  # noqa: BLE001 - surface anything unexpected
        raise LoadError(f"Unexpected failure during load: {exc}") from exc

    stats.verified = verify_load(engine, logger=logger)
    stats.duration_seconds = time.time() - started
    logger.info("Load complete in %.2fs: %s", stats.duration_seconds, stats.tables)
    logger.info("Rows now in database: %s", stats.verified)
    return stats


def verify_load(engine: Engine, logger=None) -> dict[str, int]:
    """Count the rows actually present in every table after the load."""
    counts: dict[str, int] = {}
    query = """
        SELECT 'teams' AS table_name, COUNT(*) FROM teams
        UNION ALL SELECT 'players', COUNT(*) FROM players
        UNION ALL SELECT 'matches', COUNT(*) FROM matches
        UNION ALL SELECT 'match_innings', COUNT(*) FROM match_innings
        UNION ALL SELECT 'batting_performance', COUNT(*) FROM batting_performance
        UNION ALL SELECT 'bowling_performance', COUNT(*) FROM bowling_performance
    """
    try:
        with engine.connect() as connection:
            for name, count in connection.execute(text(query)):
                counts[name] = int(count)
    except SQLAlchemyError as exc:
        if logger is not None:
            logger.warning("Could not verify row counts: %s", exc)
    return counts


def test_connection(database_url: Optional[str]) -> tuple[bool, str]:
    """Health check kept for direct use; the pipeline uses
    :func:`src.db_setup.check_connection`, which also explains the failure."""
    try:
        engine = get_engine(database_url or "")
        with engine.connect() as connection:
            version = connection.execute(text("SELECT version()")).scalar_one()
        return True, str(version).split(" on ")[0]
    except Exception as exc:  # noqa: BLE001 - reported to the user, not raised
        return False, str(exc).split("\n")[0]
