
"""Tests for the loading stage helpers.

The database itself is not required: the SQL splitting, row conversion and
foreign-key resolution are pure functions, and load_all supports a dry run.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from src.load import (
    COLUMN_SETS,
    _build_innings_rows,
    _build_match_rows,
    _build_performance_rows,
    _records,
    load_all,
    split_sql,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_FILE = PROJECT_ROOT / "sql" / "cricket.sql"


# --------------------------------------------------------------------------- #
# SQL splitting
# --------------------------------------------------------------------------- #

def test_split_sql_ignores_comments():
    script = """
    -- a leading comment with ; inside it
    CREATE TABLE a (id INT);
    /* block comment ; here */
    CREATE INDEX b ON a (id);
    """

    statements = split_sql(script)

    assert len(statements) == 2
    assert statements[0].startswith("CREATE TABLE")
    assert statements[1].startswith("CREATE INDEX")


def test_split_sql_keeps_semicolons_inside_strings():
    script = "INSERT INTO t VALUES ('a;b');\nSELECT 1;"

    statements = split_sql(script)

    assert len(statements) == 2
    assert "'a;b'" in statements[0]


def test_schema_file_contains_all_tables():
    statements = split_sql(
        SCHEMA_FILE.read_text(encoding="utf-8")
    )
    joined = " ".join(statements).lower()

    required_tables = (
        "teams",
        "players",
        "matches",
        "match_innings",
        "batting_performance",
        "bowling_performance",
    )

    for table in required_tables:
        assert f"create table if not exists {table}" in joined

    assert "foreign key" in joined
    assert "check (" in joined
    assert len(statements) > 20


# --------------------------------------------------------------------------- #
# Row conversion
# --------------------------------------------------------------------------- #

def test_records_converts_nan_to_none():
    frame = pd.DataFrame({"a": [1.0, None], "b": ["x", None]})

    rows = _records(frame, ["a", "b"])

    assert rows[0] == {"a": 1.0, "b": "x"}
    assert rows[1]["a"] is None
    assert rows[1]["b"] is None


def test_records_ignores_columns_that_do_not_exist():
    frame = pd.DataFrame({"a": [1]})

    assert _records(frame, ["a", "missing"]) == [{"a": 1}]


def test_records_of_empty_frame_is_empty():
    assert _records(pd.DataFrame(), ["a"]) == []


# --------------------------------------------------------------------------- #
# Foreign-key resolution
# --------------------------------------------------------------------------- #

def test_match_rows_resolve_team_ids():
    frame = pd.DataFrame(
        {
            "match_key": ["m1"],
            "match_date": ["2026-01-01"],
            "format": ["t20i"],
            "team1_address": ["india"],
            "team2_address": ["australia"],
            "toss_winner_name": ["India"],
            "winner_name": ["Australia"],
            "status": ["completed"],
        }
    )

    rows = _build_match_rows(
        frame,
        {"india": 1, "australia": 2},
        {"India": 1, "Australia": 2},
        logger=_Quiet(),
    )

    assert rows[0]["team1_id"] == 1
    assert rows[0]["team2_id"] == 2
    assert rows[0]["toss_winner_id"] == 1
    assert rows[0]["winner_team_id"] == 2


def test_match_rows_skip_unresolvable_teams():
    frame = pd.DataFrame(
        {
            "match_key": ["m1"],
            "match_date": ["2026-01-01"],
            "format": ["t20i"],
            "team1_address": ["india"],
            "team2_address": ["ghost"],
            "status": ["completed"],
        }
    )

    rows = _build_match_rows(
        frame,
        {"india": 1},
        {},
        logger=_Quiet(),
    )

    assert rows == []


def test_innings_rows_resolve_ids():
    frame = pd.DataFrame(
        {
            "match_key": ["m1"],
            "innings_number": [1],
            "batting_team_address": ["india"],
            "bowling_team_address": ["australia"],
            "total_runs": [150],
            "total_wickets": [6],
            "total_balls": [120],
            "overs_display": [20.0],
            "extras": [8],
            "run_rate": [7.5],
            "is_super_over": [False],
        }
    )

    rows = _build_innings_rows(
        frame,
        {"m1": 10},
        {"india": 1, "australia": 2},
        logger=_Quiet(),
    )

    assert rows[0]["match_id"] == 10
    assert rows[0]["batting_team_id"] == 1
    assert rows[0]["bowling_team_id"] == 2


def test_batting_rows_resolve_ids():
    frame = pd.DataFrame(
        {
            "match_key": ["m1"],
            "innings_number": [1],
            "player_address": ["a-rao"],
            "team_address": ["india"],
            "runs": [30],
            "balls_faced": [20],
            "fours": [3],
            "sixes": [1],
            "is_not_out": [False],
            "strike_rate": [150.0],
        }
    )

    rows = _build_performance_rows(
        frame,
        "batting_performance",
        {"m1": 5},
        {"india": 1},
        {"a-rao": 7},
        _Quiet(),
    )

    assert rows[0]["match_id"] == 5
    assert rows[0]["player_id"] == 7
    assert rows[0]["runs"] == 30


# --------------------------------------------------------------------------- #
# Dry run
# --------------------------------------------------------------------------- #

def test_dry_run_reports_planned_rows(transformed):
    stats = load_all(
        frames=transformed.frames,
        database_url=None,
        schema_file=SCHEMA_FILE,
        run_id="test-run",
        dry_run=True,
    )

    assert stats.dry_run is True
    assert stats.tables["matches"] == len(transformed.frames["matches"])
    assert stats.tables["batting_performance"] == len(
        transformed.frames["batting"]
    )
    assert stats.total_rows > 0


def test_column_sets_cover_every_target_table():
    assert set(COLUMN_SETS) == {
        "teams",
        "players",
        "matches",
        "match_innings",
        "batting_performance",
        "bowling_performance",
    }


class _Quiet:
    """A logger stand-in for the row builders."""

    def warning(self, *args, **kwargs):
        pass

    def info(self, *args, **kwargs):
        pass
