"""Tests for the validation stage.

Each test builds a tiny DataFrame with exactly one problem and asserts that the
problem is *classified* correctly - impossible data is dropped, unusual but legal
cricket is kept and flagged.
"""

from __future__ import annotations

import pandas as pd

from src.validate import validate_dataset


def _matches(**overrides) -> pd.DataFrame:
    base = {
        "match_key": ["m1", "m2"],
        "match_date": pd.to_datetime(["2026-01-01", "2026-01-02"]),
        "team1_address": ["india", "india"],
        "team2_address": ["australia", "england"],
        "team1_name": ["India", "India"],
        "team2_name": ["Australia", "England"],
        "venue": ["Wankhede Stadium", "Eden Gardens"],
        "format": ["t20i", "t20i"],
        "status": ["completed", "completed"],
        "winner_name": ["India", "England"],
        "competition": ["Series", "Series"],
        "season": ["2026", "2026"],
    }
    base.update(overrides)
    return pd.DataFrame(base)


def _batting(**overrides) -> pd.DataFrame:
    base = {
        "match_key": ["m1"],
        "innings_number": [1],
        "player_address": ["a-rao"],
        "player_name": ["A Rao"],
        "team_address": ["india"],
        "team_name": ["India"],
        "batting_position": [1],
        "runs": [30],
        "balls_faced": [20],
        "fours": [3],
        "sixes": [1],
        "dismissal": ["c X b Y"],
        "is_not_out": [False],
        "strike_rate": [150.0],
        "boundary_runs": [18],
        "boundary_pct": [60.0],
    }
    base.update(overrides)
    return pd.DataFrame(base)


def _bowling(**overrides) -> pd.DataFrame:
    base = {
        "match_key": ["m1"],
        "innings_number": [1],
        "player_address": ["b-hale"],
        "player_name": ["B Hale"],
        "team_address": ["australia"],
        "team_name": ["Australia"],
        "balls_bowled": [24],
        "runs_conceded": [30],
        "wickets": [2],
        "economy": [7.5],
    }
    base.update(overrides)
    return pd.DataFrame(base)


def _innings(**overrides) -> pd.DataFrame:
    base = {
        "match_key": ["m1"],
        "innings_number": [1],
        "batting_team_address": ["india"],
        "bowling_team_address": ["australia"],
        "total_runs": [34],
        "total_wickets": [2],
        "total_balls": [120],
        "extras": [4],
        "run_rate": [1.7],
    }
    base.update(overrides)
    return pd.DataFrame(base)


def _frames(**overrides) -> dict:
    frames = {
        "matches": _matches(),
        "teams": pd.DataFrame(
            {"team_address": ["india", "australia", "england"], "team_name": ["India", "Australia", "England"]}
        ),
        "players": pd.DataFrame({"player_address": ["a-rao", "b-hale"], "player_name": ["A Rao", "B Hale"]}),
        "innings": _innings(),
        "batting": _batting(),
        "bowling": _bowling(),
    }
    frames.update(overrides)
    return frames


def _run(frames: dict):
    return validate_dataset(frames, source="test")


# --------------------------------------------------------------------------- #
# Completeness / uniqueness
# --------------------------------------------------------------------------- #
def test_missing_match_id_is_rejected():
    frames = _frames(matches=_matches(match_key=[None, "m2"]))
    cleaned, report = _run(frames)
    assert len(cleaned["matches"]) == 1
    assert report.tables["matches"].invalid_records == 1


def test_duplicate_match_id_is_flagged():
    duplicate = pd.concat([_matches().iloc[[0]], _matches().iloc[[0]]], ignore_index=True)
    frames = _frames(matches=duplicate)
    cleaned, report = _run(frames)
    check = next(c for c in report.checks if c.table == "matches" and c.check == "duplicate match_id")
    assert check.failed_rows == 1
    assert len(cleaned["matches"]) == 1


def test_missing_balls_is_a_warning_not_an_error():
    frames = _frames(batting=_batting(balls_faced=[None], strike_rate=[None], boundary_pct=[60.0]))
    cleaned, report = _run(frames)
    assert len(cleaned["batting"]) == 1                     # kept
    assert report.tables["batting"].invalid_records == 0
    check = next(c for c in report.checks if c.check == "balls_faced present")
    assert check.failed_rows == 1
    assert check.severity == "warning"


# --------------------------------------------------------------------------- #
# Validity
# --------------------------------------------------------------------------- #
def test_negative_runs_are_rejected():
    frames = _frames(batting=_batting(runs=[-5], boundary_runs=[0], boundary_pct=[0.0], strike_rate=[-25.0]))
    cleaned, report = _run(frames)
    assert cleaned["batting"].empty
    check = next(c for c in report.checks if c.check == "runs not negative")
    assert check.failed_rows == 1


def test_boundaries_larger_than_runs_are_rejected():
    frames = _frames(batting=_batting(fours=[25], sixes=[5]))
    cleaned, report = _run(frames)
    assert cleaned["batting"].empty
    check = next(c for c in report.checks if c.check == "boundary runs do not exceed total runs")
    assert check.failed_rows == 1


def test_invalid_wicket_count_is_rejected():
    frames = _frames(bowling=_bowling(wickets=[12]))
    cleaned, report = _run(frames)
    assert cleaned["bowling"].empty
    check = next(c for c in report.checks if c.check == "wickets within 0-10")
    assert check.failed_rows == 1


def test_impossible_innings_wickets_are_rejected():
    frames = _frames(innings=_innings(total_wickets=[13]))
    cleaned, report = _run(frames)
    assert cleaned["innings"].empty


def test_future_match_date_is_only_a_warning():
    frames = _frames(matches=_matches(match_date=pd.to_datetime(["2099-01-01", "2026-01-02"])))
    cleaned, report = _run(frames)
    assert len(cleaned["matches"]) == 2
    check = next(c for c in report.checks if c.check == "match_date not in the future")
    assert check.failed_rows == 1


# --------------------------------------------------------------------------- #
# Cricket-specific: unusual but legal
# --------------------------------------------------------------------------- #
def test_runs_without_a_legal_ball_is_kept_and_flagged():
    frames = _frames(
        batting=_batting(runs=[4], balls_faced=[0], fours=[0], sixes=[0], strike_rate=[None],
                         boundary_runs=[0], boundary_pct=[0.0])
    )
    cleaned, report = _run(frames)
    assert len(cleaned["batting"]) == 1
    assert bool(cleaned["batting"].iloc[0]["is_suspicious"]) is True
    check = next(c for c in report.checks if c.check == "runs without a legal ball")
    assert check.severity == "warning"
    assert check.failed_rows == 1


def test_inconsistent_strike_rate_is_rejected():
    frames = _frames(batting=_batting(strike_rate=[999.0]))
    cleaned, report = _run(frames)
    assert cleaned["batting"].empty
    check = next(c for c in report.checks if c.check == "strike_rate is consistent")
    assert check.failed_rows == 1


# --------------------------------------------------------------------------- #
# Referential integrity
# --------------------------------------------------------------------------- #
def test_batting_row_with_unknown_player_is_dropped():
    frames = _frames(batting=_batting(player_address=["ghost-player"], player_name=["Ghost Player"]))
    cleaned, report = _run(frames)
    assert cleaned["batting"].empty
    check = next(c for c in report.checks if c.check == "batting.player resolves")
    assert check.failed_rows == 1


def test_batting_row_with_unknown_match_is_dropped():
    frames = _frames(batting=_batting(match_key=["m-unknown"]))
    cleaned, report = _run(frames)
    assert cleaned["batting"].empty
    check = next(c for c in report.checks if c.check == "batting.match resolves")
    assert check.failed_rows == 1


def test_innings_total_mismatch_is_a_warning():
    # batting 30 + extras 4 = 34, innings says 99
    frames = _frames(innings=_innings(total_runs=[99], run_rate=[4.95]))
    cleaned, report = _run(frames)
    assert len(cleaned["innings"]) == 1
    check = next(c for c in report.checks if c.check == "innings total matches batting sum")
    assert check.failed_rows == 1
    assert check.severity == "warning"


# --------------------------------------------------------------------------- #
# Report shape
# --------------------------------------------------------------------------- #
def test_report_contains_every_required_section():
    _, report = _run(_frames())
    payload = report.as_dict()
    assert set(payload) == {
        "generated_at", "source", "summary", "tables", "checks", "raw_vs_clean", "cleaning_actions"
    }
    summary = payload["summary"]
    for key in ("total_records", "valid_records", "invalid_records", "suspicious_records", "duplicates_removed"):
        assert key in summary
    table = payload["tables"]["batting"]
    assert "missing_by_column" in table
    assert "runs" in table["missing_by_column"]


def test_report_renders_as_text():
    _, report = _run(_frames())
    text = report.to_text()
    assert "DATA QUALITY REPORT" in text
    assert "MISSING VALUES BY COLUMN" in text
    assert "CHECKS" in text


def test_clean_data_passes_every_error_check():
    _, report = _run(_frames())
    assert report.summary()["invalid_records"] == 0
    assert all(check.failed_rows == 0 for check in report.checks if check.severity == "error")
