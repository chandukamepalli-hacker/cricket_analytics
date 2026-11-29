"""Tests for the transformation stage.

Covers the operations the assignment lists explicitly: duplicate removal, missing
value handling, team/player standardisation, date and numeric conversion,
strike-rate / boundary / economy calculation and zero-denominator safety.
"""

from __future__ import annotations

import pandas as pd
import pytest

from src.transform import (
    PLAYER_ALIASES,
    balls_to_overs,
    overs_to_balls,
    parse_date,
    parse_result,
    parse_toss,
    safe_divide,
    slugify,
    standardize_player_name,
    standardize_team,
    to_int,
    transform_raw,
)


# --------------------------------------------------------------------------- #
# Overs <-> balls (the classic cricket conversion trap)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "value, expected",
    [
        ("4.5", 29),      # 4 overs + 5 balls, NOT 4.5 * 6
        (4.5, 29),
        ("20", 120),
        (20, 120),
        ("0.0", 0),
        (0, 0),
        ("12.1", 73),
        ("4.6", None),    # impossible: 6 balls in an over
        ("-1", None),
        (None, None),
        ("", None),
        ("n/a", None),
        ("abc", None),
    ],
)
def test_overs_to_balls(value, expected):
    assert overs_to_balls(value) == expected


@pytest.mark.parametrize("balls, expected", [(29, 4.5), (73, 12.1), (120, 20.0), (0, 0.0), (None, None)])
def test_balls_to_overs(balls, expected):
    assert balls_to_overs(balls) == expected


# --------------------------------------------------------------------------- #
# Standardisation
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "address, name, expected",
    [
        ("srilanka", "Srilanka", ("sri-lanka", "Sri Lanka")),
        ("sri-lanka", "Sri Lanka ", ("sri-lanka", "Sri Lanka")),
        ("west-indies", "West Indies", ("west-indies", "West Indies")),
        ("usa", "USA", ("united-states-of-america", "United States of America")),
        ("royal-challengers-bangalore", "RCB", ("royal-challengers-bengaluru", "Royal Challengers Bengaluru")),
    ],
)
def test_standardize_team(address, name, expected):
    assert standardize_team(address, name) == expected


def test_standardize_team_unknown_side_keeps_its_name():
    address, display = standardize_team("some-new-side", "Some New Side")
    assert address == "some-new-side"
    assert display == "Some New Side"


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("R.  Menon", "R Menon"),          # stray period + double space
        ("  A   Rao ", "A Rao"),           # padding + repeated spaces
        ("SOME PLAYER", "Some Player"),    # ALL CAPS with no alias
        ("VIRAT KOHLI", "V Kohli"),        # ALL CAPS that also has a documented alias
        ("M.S. Dhoni", "MS Dhoni"),        # documented alias
        ("Virat Kohli", "V Kohli"),        # documented alias
        (None, "Unknown Player"),
    ],
)
def test_standardize_player_name(raw, expected):
    assert standardize_player_name(raw) == expected


def test_player_alias_map_is_documented():
    assert PLAYER_ALIASES["virat kohli"] == "V Kohli"
    assert all(key == key.lower() for key in PLAYER_ALIASES)


def test_slugify():
    assert slugify("Sri Lanka ") == "sri-lanka"
    assert slugify("Royal Challengers & Co") == "royal-challengers-and-co"


# --------------------------------------------------------------------------- #
# Parsing helpers
# --------------------------------------------------------------------------- #
def test_parse_date_converts_strings():
    parsed = parse_date("2026-09-17")
    assert parsed == pd.Timestamp("2026-09-17")


@pytest.mark.parametrize("value", [None, "", "not-a-date"])
def test_parse_date_returns_none_for_invalid(value):
    assert parse_date(value) is None


def test_parse_result_runs_margin():
    parsed = parse_result("India won by 10 runs", ["India", "Australia"])
    assert parsed["winner_name"] == "India"
    assert parsed["margin_runs"] == 10
    assert parsed["status"] == "completed"


def test_parse_result_wickets_margin():
    parsed = parse_result("England won by 6 wickets", ["Sri Lanka", "England"])
    assert parsed["winner_name"] == "England"
    assert parsed["margin_wickets"] == 6
    assert parsed["margin_runs"] is None


@pytest.mark.parametrize(
    "text, status",
    [("Match tied", "tied"), ("No result", "no_result"), ("Match abandoned", "abandoned"), ("Match drawn", "draw")],
)
def test_parse_result_statuses(text, status):
    assert parse_result(text, ["India", "Australia"])["status"] == status


def test_parse_result_handles_missing_text():
    parsed = parse_result(None, ["India", "Australia"])
    assert parsed["status"] == "unknown"
    assert parsed["winner_name"] is None


def test_parse_toss():
    assert parse_toss("England, chose to field", ["Sri Lanka", "England"]) == ("England", "field")
    assert parse_toss("India, chose to bat", ["India", "Australia"]) == ("India", "bat")
    assert parse_toss(None) == (None, None)


def test_to_int_and_safe_divide():
    assert to_int("12") == 12
    assert to_int("abc") is None
    assert to_int(None) is None
    assert safe_divide(30, 20, 100) == 150.0
    assert safe_divide(30, 0, 100) is None      # zero denominator
    assert safe_divide(None, 20) is None        # missing numerator


# --------------------------------------------------------------------------- #
# Full transform
# --------------------------------------------------------------------------- #
def test_transform_builds_every_table(transformed):
    frames = transformed.frames
    assert set(frames) == {"matches", "teams", "players", "innings", "batting", "bowling"}
    assert len(frames["matches"]) == 2
    assert len(frames["innings"]) == 4
    assert len(frames["batting"]) == 5
    assert len(frames["bowling"]) == 5
    assert set(frames["teams"]["team_name"]) == {"India", "Australia", "England"}


def test_transform_removes_duplicate_matches(raw_payload):
    duplicated = dict(raw_payload)
    duplicated["matches"] = raw_payload["matches"] + [raw_payload["matches"][0]]
    result = transform_raw(duplicated)
    assert len(result.frames["matches"]) == 2
    assert result.stats.duplicates_removed["matches"] == 1


def test_transform_converts_types(transformed):
    matches = transformed.frames["matches"]
    assert pd.api.types.is_datetime64_any_dtype(matches["match_date"])
    batting = transformed.frames["batting"]
    assert pd.api.types.is_numeric_dtype(batting["runs"])
    assert pd.api.types.is_numeric_dtype(batting["balls_faced"])


def test_transform_fills_blank_boundaries_with_zero(transformed):
    batting = transformed.frames["batting"]
    pillai = batting[batting["player_name"] == "V Pillai"].iloc[0]
    assert pillai["fours"] == 0
    assert pillai["sixes"] == 0


def test_transform_computes_strike_rate(transformed):
    batting = transformed.frames["batting"]
    rao = batting[batting["player_name"] == "A Rao"].iloc[0]
    assert rao["strike_rate"] == pytest.approx(150.0)          # 30 runs off 20 balls
    assert rao["boundary_runs"] == 18                          # 3*4 + 1*6
    assert rao["boundary_pct"] == pytest.approx(60.0)          # 18/30


def test_transform_computes_economy_from_balls(transformed):
    bowling = transformed.frames["bowling"]
    whitlock = bowling[bowling["player_name"] == "C Whitlock"].iloc[0]
    assert whitlock["balls_bowled"] == 29                      # "4.5" overs
    assert whitlock["economy"] == pytest.approx(6.21, abs=0.01)  # 30 runs / 4.833 overs
    # No wickets -> strike rate and average must be NULL, never a division error.
    assert pd.isna(whitlock["bowling_strike_rate"])
    assert pd.isna(whitlock["bowling_average"])


def test_transform_parses_winner_and_toss(transformed):
    matches = transformed.frames["matches"].set_index("match_key")
    first = matches.loc["2026-01-10-india-v-australia"]
    assert first["winner_name"] == "India"
    assert first["margin_runs"] == 10
    assert first["toss_decision"] == "bat"
    tied = matches.loc["2026-01-12-india-v-england"]
    assert tied["status"] == "tied"
    assert pd.isna(tied["winner_name"])


def test_transform_keeps_batting_position(transformed):
    batting = transformed.frames["batting"]
    positions = batting.sort_values("batting_position")["batting_position"].tolist()
    assert positions[0] == 1
    assert max(positions) <= 11


def test_transform_handles_empty_payload():
    result = transform_raw({"matches": [], "match_details": {}, "scorecards": {}})
    assert result.frames["matches"].empty
    assert result.stats.raw_counts["matches"] == 0


def test_transform_on_sample_fixture(sample_payload):
    result = transform_raw(sample_payload)
    frames = result.frames
    assert len(frames["matches"]) >= 20
    assert frames["batting"]["runs"].notna().all()
    # Standardisation actually happened on the fixture's injected variants.
    assert "sri-lanka" in set(frames["teams"]["team_address"])
    assert "R Menon" in set(frames["players"]["player_name"])
