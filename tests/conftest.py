"""Shared pytest fixtures.

The tests never touch the network or a live database: every fixture is either a
small in-memory payload or the bundled synthetic sample file.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.transform import transform_raw

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_FILE = PROJECT_ROOT / "data" / "raw" / "sample" / "raw_cricket_data.json"


def _innings(team: str, name: str, runs: int, wickets: int, overs: str, extras: int, batting, bowling, number: int = 1) -> dict:
    return {
        "innings": number,
        "team": team,
        "name": name,
        "runs": runs,
        "wickets": wickets,
        "overs": overs,
        "run_rate": round(runs * 6 / (int(overs.split(".")[0]) * 6 + int(overs.split(".")[1])), 2),
        "extras": extras,
        "is_super_over": False,
        "batting": batting,
        "did_not_bat": [],
        "fall_of_wickets": [],
        "bowling": bowling,
    }


@pytest.fixture
def raw_payload() -> dict:
    """A tiny two-match payload in the exact shape the API returns."""
    match_one = "2026-01-10-india-v-australia"
    match_two = "2026-01-12-india-v-england"

    scorecard_one = {
        "match": match_one,
        "result": "India won by 10 runs",
        "innings": [
            _innings(
                "india", "India", 60, 2, "10.0", 4,
                batting=[
                    {"player": "a-rao", "name": "A Rao", "dismissal": "c X b Y", "out": True, "runs": 30, "balls": 20, "fours": 3, "sixes": 1},
                    {"player": "v-pillai", "name": "V  Pillai", "dismissal": "not out", "out": False, "runs": 26, "balls": 40, "fours": None, "sixes": None},
                ],
                bowling=[
                    {"player": "b-hale", "name": "B Hale", "overs": "5.0", "maidens": 0, "runs": 30, "wickets": 1},
                    {"player": "c-whitlock", "name": "C Whitlock", "overs": "4.5", "maidens": 0, "runs": 30, "wickets": 0},
                ],
            ),
            _innings(
                "australia", "Australia", 50, 3, "10.0", 2, number=2,
                batting=[
                    {"player": "b-hale", "name": "B Hale", "dismissal": "b A Rao", "out": True, "runs": 48, "balls": 55, "fours": 4, "sixes": 1},
                ],
                bowling=[
                    {"player": "a-rao", "name": "A Rao", "overs": "6.0", "maidens": 1, "runs": 24, "wickets": 2},
                ],
            ),
        ],
        "weather": [],
    }

    scorecard_two = {
        "match": match_two,
        "result": "Match tied",
        "innings": [
            _innings(
                "india", "India", 80, 4, "20.0", 6,
                batting=[
                    {"player": "a-rao", "name": "A Rao", "dismissal": "not out", "out": False, "runs": 74, "balls": 60, "fours": 6, "sixes": 2},
                ],
                bowling=[
                    {"player": "j-ashdown", "name": "J Ashdown", "overs": "4.0", "maidens": 0, "runs": 20, "wickets": 2},
                ],
            ),
            _innings(
                "england", "England", 80, 5, "20.0", 6, number=2,
                batting=[
                    {"player": "j-ashdown", "name": "J Ashdown", "dismissal": "not out", "out": False, "runs": 74, "balls": 60, "fours": 6, "sixes": 2},
                ],
                bowling=[
                    {"player": "a-rao", "name": "A Rao", "overs": "4.0", "maidens": 0, "runs": 20, "wickets": 2},
                ],
            ),
        ],
        "weather": [],
    }

    def detail(key: str, date: str, team1: tuple[str, str], team2: tuple[str, str], toss: str, result: str) -> dict:
        return {
            "match": key,
            "date": date,
            "end_date": date,
            "format": "t20i",
            "gender": "male",
            "teams": [{"team": team1[0], "name": team1[1]}, {"team": team2[0], "name": team2[1]}],
            "result": result,
            "coverage": "full",
            "competition": {"competition": "sample-series", "name": "Sample Series"},
            "season": "2026",
            "stage": "Match 1",
            "official_number": 1,
            "venue": {"venue": "wankhede-stadium", "name": "Wankhede Stadium", "city": "Mumbai"},
            "toss": toss,
            "rain_rule": None,
            "innings": [
                {"team": team1[0], "runs": 60, "wickets": 2, "overs": "10.0", "innings_declared": False, "is_super_over": False, "chase_target": None},
                {"team": team2[0], "runs": 50, "wickets": 3, "overs": "10.0", "innings_declared": False, "is_super_over": False, "chase_target": 61},
            ],
            "player_of_the_match": [{"player": "a-rao", "name": "A Rao"}],
            "officials": {},
        }

    list_rows = [
        {
            "match": match_one,
            "date": "2026-01-10",
            "format": "t20i",
            "gender": "male",
            "coverage": "full",
            "competition": "Sample Series",
            "stage": "Match 1",
            "ground": None,
            "official_number": 1,
            "teams": [
                {"team": "india", "name": "India", "score": "60/2", "overs": "10.0", "won": True},
                {"team": "australia", "name": "Australia", "score": "50/3", "overs": "10.0", "won": False},
            ],
            "result": "India won by 10 runs",
        },
        {
            "match": match_two,
            "date": "2026-01-12",
            "format": "t20i",
            "gender": "male",
            "coverage": "full",
            "competition": "Sample Series",
            "stage": "Match 2",
            "ground": None,
            "official_number": 2,
            "teams": [
                {"team": "india", "name": "India", "score": "80/4", "overs": "20.0", "won": False},
                {"team": "england", "name": "England", "score": "80/5", "overs": "20.0", "won": False},
            ],
            "result": "Match tied",
        },
    ]

    return {
        "provenance": {"provider": "pytest fixture", "synthetic": True},
        "matches": list_rows,
        "match_details": {
            match_one: {"data": detail(match_one, "2026-01-10", ("india", "India"), ("australia", "Australia"), "India, chose to bat", "India won by 10 runs")},
            match_two: {"data": detail(match_two, "2026-01-12", ("india", "India"), ("england", "England"), "England, chose to field", "Match tied")},
        },
        "scorecards": {
            match_one: {"data": scorecard_one},
            match_two: {"data": scorecard_two},
        },
        "failures": [],
    }


@pytest.fixture
def transformed(raw_payload):
    """The transform output for :func:`raw_payload`."""
    return transform_raw(raw_payload)


@pytest.fixture
def sample_payload() -> dict:
    """The bundled synthetic fixture (skipped if it has not been generated)."""
    if not SAMPLE_FILE.exists():
        pytest.skip("sample fixture missing - run scripts/generate_sample_data.py")
    with SAMPLE_FILE.open("r", encoding="utf-8") as handle:
        return json.load(handle)
