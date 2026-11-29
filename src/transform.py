"""Transformation stage - flatten the raw JSON into clean, analysis-ready tables.

The raw payload is never modified.  This module produces six DataFrames:

===========  ==========================================================================
teams        one row per side (standardised address + display name)
players      one row per player (stable API address + standardised display name)
matches      one row per match (date, format, venue, teams, toss, winner, margin, status)
innings      one row per innings (batting/bowling team, runs, wickets, balls, extras)
batting      one row per batter per innings (runs, balls, 4s, 6s, dismissal, position)
bowling      one row per bowler per innings (balls, runs conceded, wickets, maidens)
===========  ==========================================================================

Every cleaning step is deliberate and is recorded in :class:`TransformStats` so the
data-quality report can show *raw vs clean* counts and the reason for each action.

Cricket correctness
-------------------
* Overs are converted to balls with :func:`overs_to_balls`: ``4.5`` overs means
  4 overs + 5 balls = **29 balls**, never ``4.5 * 6``.  All bowling rates are
  computed from balls bowled, not from the decimal overs figure.
* Strike rate = runs / balls * 100.  Economy = runs conceded * 6 / balls bowled.
  Bowling strike rate = balls / wickets.  Every division is guarded against a
  zero (or missing) denominator and returns ``None`` instead of ``inf``.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional

import pandas as pd

LOGGER_NAME = "cricket_etl.transform"

# --------------------------------------------------------------------------- #
# 1. Documented standardisation maps
# --------------------------------------------------------------------------- #
#: Address (slug) variants that mean the same side -> canonical address.
TEAM_ADDRESS_ALIASES: dict[str, str] = {
    "srilanka": "sri-lanka",
    "westindies": "west-indies",
    "windies": "west-indies",
    "wi": "west-indies",
    "newzealand": "new-zealand",
    "southafrica": "south-africa",
    "united-states": "united-states-of-america",
    "usa": "united-states-of-america",
    "us": "united-states-of-america",
    "uae": "united-arab-emirates",
    "emirates": "united-arab-emirates",
    "png": "papua-new-guinea",
    "hongkong": "hong-kong",
    "royal-challengers-bangalore": "royal-challengers-bengaluru",
    "rcb": "royal-challengers-bengaluru",
    "delhi-daredevils": "delhi-capitals",
    "dd": "delhi-capitals",
    "kings-xi-punjab": "punjab-kings",
    "kxip": "punjab-kings",
    "kochi-tuskers": "kochi-tuskers-kerala",
    "rising-pune": "rising-pune-supergiant",
}

#: Canonical address -> official display name used everywhere downstream.
TEAM_DISPLAY_NAMES: dict[str, str] = {
    "afghanistan": "Afghanistan",
    "australia": "Australia",
    "bangladesh": "Bangladesh",
    "bermuda": "Bermuda",
    "canada": "Canada",
    "england": "England",
    "hong-kong": "Hong Kong",
    "india": "India",
    "ireland": "Ireland",
    "kenya": "Kenya",
    "namibia": "Namibia",
    "nepal": "Nepal",
    "netherlands": "Netherlands",
    "new-zealand": "New Zealand",
    "oman": "Oman",
    "pakistan": "Pakistan",
    "papua-new-guinea": "Papua New Guinea",
    "scotland": "Scotland",
    "south-africa": "South Africa",
    "sri-lanka": "Sri Lanka",
    "united-arab-emirates": "United Arab Emirates",
    "united-states-of-america": "United States of America",
    "west-indies": "West Indies",
    "zimbabwe": "Zimbabwe",
    # IPL franchises (frequently written in several ways by different sources)
    "chennai-super-kings": "Chennai Super Kings",
    "deccan-chargers": "Deccan Chargers",
    "delhi-capitals": "Delhi Capitals",
    "gujarat-lions": "Gujarat Lions",
    "gujarat-titans": "Gujarat Titans",
    "kolkata-knight-riders": "Kolkata Knight Riders",
    "kochi-tuskers-kerala": "Kochi Tuskers Kerala",
    "lucknow-super-giants": "Lucknow Super Giants",
    "mumbai-indians": "Mumbai Indians",
    "punjab-kings": "Punjab Kings",
    "pune-warriors-india": "Pune Warriors India",
    "rajasthan-royals": "Rajasthan Royals",
    "rising-pune-supergiant": "Rising Pune Supergiant",
    "royal-challengers-bengaluru": "Royal Challengers Bengaluru",
    "sunrisers-hyderabad": "Sunrisers Hyderabad",
}

#: Player spelling variants seen in the wild -> one canonical display name.
#: Keyed by a *normalised* name (see :func:`_normalise_name_key`).
PLAYER_ALIASES: dict[str, str] = {
    "m s dhoni": "MS Dhoni",
    "ms dhoni": "MS Dhoni",
    "mahendra singh dhoni": "MS Dhoni",
    "v kohli": "V Kohli",
    "virat kohli": "V Kohli",
    "r g sharma": "RG Sharma",
    "rg sharma": "RG Sharma",
    "rohit gurunath sharma": "RG Sharma",
    "s t curran": "ST Curran",
    "sam curran": "ST Curran",
    "j e root": "JE Root",
    "joe root": "JE Root",
}

#: Format codes the API uses -> a short, consistent label.
FORMAT_LABELS: dict[str, str] = {
    "test": "Test",
    "odi": "ODI",
    "t20i": "T20I",
    "t20": "T20",
    "one-day": "One-day",
    "multi-day": "Multi-day",
}


# --------------------------------------------------------------------------- #
# 2. Scalar helpers
# --------------------------------------------------------------------------- #
def _is_missing(value: Any) -> bool:
    """True for None, NaN/NaT and blank strings - the four shapes of 'missing'."""
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    if isinstance(value, str) and not value.strip():
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):  # pragma: no cover - exotic objects
        return False


def slugify(value: Any) -> str:
    """Lower-case, punctuation-free, hyphen-separated form used as a natural key."""
    if _is_missing(value):
        return ""
    text = str(value).strip().lower().replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")


def standardize_team(address: Any, name: Any = None) -> tuple[str, str]:
    """Return ``(canonical_address, display_name)`` for one side.

    Resolution order: explicit alias map -> display-name map -> the name the
    source supplied -> a title-cased version of the address.
    """
    raw = slugify(address) or slugify(name)
    canonical = TEAM_ADDRESS_ALIASES.get(raw, raw)
    if canonical in TEAM_DISPLAY_NAMES:
        return canonical, TEAM_DISPLAY_NAMES[canonical]
    # Reverse lookup: the source gave a display name such as "Sri Lanka".
    by_name = {slugify(v): k for k, v in TEAM_DISPLAY_NAMES.items()}
    if slugify(name) in by_name:
        canonical = by_name[slugify(name)]
        return canonical, TEAM_DISPLAY_NAMES[canonical]
    display = str(name).strip() if not _is_missing(name) else (raw.replace("-", " ").title() if raw else "Unknown")
    return canonical or "unknown", display


def _normalise_name_key(value: Any) -> str:
    if _is_missing(value):
        return ""
    text = str(value)
    text = re.sub(r"\.", " ", text)            # "M.S. Dhoni" -> "M S Dhoni"
    text = re.sub(r"\s+", " ", text).strip().lower()
    return text


def standardize_player_name(name: Any) -> str:
    """Trim, de-duplicate whitespace, drop stray dots and fix ALL-CAPS names.

    A documented alias map then folds known spelling variants onto one display
    name.  Initials are preserved in upper case because that is how scorecards
    and the API present them.
    """
    if _is_missing(name):
        return "Unknown Player"
    text = str(name)
    text = text.replace("\u00a0", " ").replace(".", " ")
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return "Unknown Player"

    key = _normalise_name_key(text)
    if key in PLAYER_ALIASES:
        return PLAYER_ALIASES[key]

    if text.isupper():  # "VIRAT KOHLI" -> "Virat Kohli"
        parts = [p if len(p) == 1 else p.capitalize() for p in text.split(" ")]
        text = " ".join(parts)
    return text


def overs_to_balls(value: Any) -> Optional[int]:
    """Convert a cricket overs figure into a whole number of balls.

    ``4.5`` -> 29, ``"12.1"`` -> 73, ``20`` -> 120, ``"0.0"`` -> 0.
    Returns ``None`` for missing or impossible input (a fraction of 6+ balls).
    """
    if _is_missing(value):
        return None
    if isinstance(value, bool):  # bool is an int subclass - reject it explicitly
        return None
    if isinstance(value, int):
        return value * 6 if value >= 0 else None
    if isinstance(value, float):
        if value < 0:
            return None
        text = f"{value:.1f}"  # 4.5 -> "4.5"; 4.0 -> "4.0"
    else:
        text = str(value).strip()
        if not text or text.lower() in {"-", "na", "n/a", "null", "none", "nan"}:
            return None
        text = text.split("/")[0].split(" ")[0]
    if "." in text:
        whole_part, frac_part = text.split(".", 1)
        frac_part = frac_part[:1]
    else:
        whole_part, frac_part = text, "0"
    try:
        whole = int(whole_part or 0)
        frac = int(frac_part or 0)
    except ValueError:
        return None
    if whole < 0 or frac < 0 or frac > 5:
        return None
    return whole * 6 + frac


def balls_to_overs(balls: Any) -> Optional[float]:
    """Render balls as a cricket overs figure: 29 -> 4.5, 73 -> 12.1."""
    if _is_missing(balls):
        return None
    try:
        total = int(balls)
    except (TypeError, ValueError):
        return None
    if total < 0:
        return None
    return round(total // 6 + (total % 6) / 10, 1)


def to_int(value: Any) -> Optional[int]:
    """Best-effort integer conversion; ``None`` when it is not a number."""
    if _is_missing(value):
        return None
    try:
        number = float(str(value).strip()) if isinstance(value, str) else float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return int(round(number))


def to_float(value: Any) -> Optional[float]:
    if _is_missing(value):
        return None
    try:
        number = float(str(value).strip()) if isinstance(value, str) else float(value)
    except (TypeError, ValueError):
        return None
    return None if (math.isnan(number) or math.isinf(number)) else number


def parse_date(value: Any) -> Optional[pd.Timestamp]:
    """Parse an ISO date (or datetime) string; returns ``None`` when unusable."""
    if _is_missing(value):
        return None
    parsed = pd.to_datetime(value, errors="coerce", format="mixed" if pd.__version__ >= "2" else None)
    if parsed is pd.NaT or pd.isna(parsed):
        return None
    return pd.Timestamp(parsed).normalize()


def safe_divide(numerator: Any, denominator: Any, scale: float = 1.0) -> Optional[float]:
    """Divide, returning ``None`` instead of an error or ``inf`` for bad input."""
    num, den = to_float(numerator), to_float(denominator)
    if num is None or den is None or den == 0:
        return None
    return round(num / den * scale, 2)


# --------------------------------------------------------------------------- #
# 3. Result / toss parsing
# --------------------------------------------------------------------------- #
_STATUS_PATTERNS: tuple[tuple[str, str], ...] = (
    ("abandoned", "abandoned"),
    ("no result", "no_result"),
    ("match tied", "tied"),
    ("tied", "tied"),
    ("match drawn", "draw"),
    ("drawn", "draw"),
)

_WON_BY = re.compile(
    r"^(?P<winner>.+?)\s+won\s+by\s+(?P<num>\d+)\s+(?P<unit>runs?|wickets?|wicket|innings[^,;]*)$",
    re.IGNORECASE,
)


def parse_result(result_text: Any, team_names: Iterable[str] = ()) -> dict[str, Any]:
    """Split the free-text result into a winner, a status and a margin.

    The API returns a sentence such as ``"England won by 6 wickets"``.  Storing
    that sentence alone makes "who won?" a string-matching exercise in every
    query, so it is parsed once here.
    """
    parsed: dict[str, Any] = {
        "winner_name": None,
        "status": "unknown",
        "margin_runs": None,
        "margin_wickets": None,
        "margin_type": None,
    }
    if _is_missing(result_text):
        return parsed

    text = re.sub(r"\s+", " ", str(result_text)).strip()
    # Drop bracketed modifiers such as "(DLS method)" before parsing.
    text = re.sub(r"\([^)]*\)", "", text).strip()
    lowered = text.lower()

    for needle, status in _STATUS_PATTERNS:
        if needle in lowered:
            parsed["status"] = status
            return parsed

    match = _WON_BY.match(text)
    if match:
        winner = match.group("winner").strip()
        number = int(match.group("num"))
        unit = match.group("unit").lower()
        if unit.startswith("run"):
            parsed.update(status="completed", margin_runs=number, margin_type="runs")
        elif unit.startswith("wicket"):
            parsed.update(status="completed", margin_wickets=number, margin_type="wickets")
        else:  # "won by an innings and 12 runs"
            parsed.update(status="completed", margin_runs=number, margin_type="innings")
        parsed["winner_name"] = _match_team(winner, team_names) or winner
        return parsed

    if "won" in lowered:
        winner = re.split(r"\swon\b", text, flags=re.IGNORECASE)[0].strip()
        parsed.update(status="completed", winner_name=_match_team(winner, team_names) or winner, margin_type="unknown")
        return parsed

    if "tie" in lowered:
        parsed["status"] = "tied"
    return parsed


def _match_team(candidate: str, team_names: Iterable[str]) -> Optional[str]:
    """Return the configured team name that best matches *candidate*."""
    cand = slugify(candidate)
    if not cand:
        return None
    best: Optional[str] = None
    for name in team_names:
        slug = slugify(name)
        if slug and (slug == cand or slug in cand or cand in slug):
            if best is None or len(slug) > len(slugify(best)):
                best = name
    return best


def parse_toss(toss_text: Any, team_names: Iterable[str] = ()) -> tuple[Optional[str], Optional[str]]:
    """``"England, chose to field"`` -> ``("England", "field")``."""
    if _is_missing(toss_text):
        return None, None
    text = str(toss_text).strip()
    winner_part, _, decision_part = text.partition(",")
    winner = _match_team(winner_part, team_names) or winner_part.strip() or None
    decision_raw = decision_part.lower()
    if "field" in decision_raw or "bowl" in decision_raw:
        decision = "field"
    elif "bat" in decision_raw:
        decision = "bat"
    else:
        decision = None
    return winner, decision


# --------------------------------------------------------------------------- #
# 4. Statistics container
# --------------------------------------------------------------------------- #
@dataclass
class TransformStats:
    """What the cleaning actually did - consumed by the quality report."""

    raw_counts: dict[str, int] = field(default_factory=dict)
    clean_counts: dict[str, int] = field(default_factory=dict)
    duplicates_removed: dict[str, int] = field(default_factory=dict)
    nulls_filled: dict[str, int] = field(default_factory=dict)
    conversions_failed: dict[str, int] = field(default_factory=dict)
    actions: list[dict[str, Any]] = field(default_factory=list)

    def record(self, table: str, action: str, rows: int, reason: str) -> None:
        if rows:
            self.actions.append({"table": table, "action": action, "rows": int(rows), "reason": reason})

    def as_dict(self) -> dict[str, Any]:
        return {
            "raw_counts": self.raw_counts,
            "clean_counts": self.clean_counts,
            "duplicates_removed": self.duplicates_removed,
            "nulls_filled": self.nulls_filled,
            "conversions_failed": self.conversions_failed,
            "actions": self.actions,
        }


@dataclass
class TransformResult:
    frames: dict[str, pd.DataFrame]
    stats: TransformStats

    def __getitem__(self, key: str) -> pd.DataFrame:
        return self.frames[key]


# --------------------------------------------------------------------------- #
# 5. Flattening: raw payload -> tidy records
# --------------------------------------------------------------------------- #
def _detail(payload: Mapping[str, Any], key: str) -> dict[str, Any]:
    entry = payload.get("match_details", {}).get(key) or {}
    return entry.get("data", entry) if isinstance(entry, dict) else {}


def _scorecard(payload: Mapping[str, Any], key: str) -> dict[str, Any]:
    entry = payload.get("scorecards", {}).get(key) or {}
    return entry.get("data", entry) if isinstance(entry, dict) else {}


def _iter_matches(payload: Mapping[str, Any]) -> Iterable[dict[str, Any]]:
    """Yield each listed match once.

    The list endpoint can repeat a match (one row per format filter), so the
    same key is skipped on its second appearance - children are never built twice.
    """
    seen: set[str] = set()
    for row in payload.get("matches", []) or []:
        if not isinstance(row, dict):
            continue
        key = row.get("match")
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        yield row


def _teams_from(row: Mapping[str, Any], detail: Mapping[str, Any]) -> list[dict[str, str]]:
    teams = detail.get("teams") or row.get("teams") or []
    cleaned: list[dict[str, str]] = []
    for team in teams:
        if isinstance(team, dict):
            cleaned.append({"team": team.get("team") or team.get("name"), "name": team.get("name")})
        elif isinstance(team, str):
            cleaned.append({"team": team, "name": team})
    return cleaned[:2]


def flatten_matches(payload: Mapping[str, Any]) -> tuple[list[dict], list[dict]]:
    """Return ``(match_records, team_records)`` from the raw payload."""
    match_records: list[dict[str, Any]] = []
    teams: dict[str, dict[str, Any]] = {}

    for row in _iter_matches(payload):
        key = row.get("match")
        if not key:
            continue
        detail = _detail(payload, key)
        score = _scorecard(payload, key)
        team_rows = _teams_from(row, detail)
        if len(team_rows) < 2:
            continue

        standardized = []
        for team in team_rows:
            address, display = standardize_team(team.get("team"), team.get("name"))
            standardized.append({"address": address, "name": display})
            teams.setdefault(address, {"team_address": address, "team_name": display})

        team1, team2 = standardized[0], standardized[1]
        match_date = parse_date(detail.get("date") or row.get("date"))
        result_text = detail.get("result") or row.get("result")
        result = parse_result(result_text, [team1["name"], team2["name"]])

        # Winner fallback: the list endpoint flags the winning side explicitly.
        if result["winner_name"] is None:
            for team_row, std in zip(team_rows, standardized):
                if team_row.get("won") is True:
                    result["winner_name"] = std["name"]
                    result["status"] = "completed" if result["status"] == "unknown" else result["status"]
                    break

        toss_winner, toss_decision = parse_toss(detail.get("toss"), [team1["name"], team2["name"]])
        venue_obj = detail.get("venue") or {}
        competition_obj = detail.get("competition")
        if isinstance(competition_obj, dict):
            competition = competition_obj.get("name") or competition_obj.get("competition")
        else:
            competition = competition_obj or row.get("competition")

        fmt = (detail.get("format") or row.get("format") or "").strip().lower()
        season = detail.get("season")
        if _is_missing(season):
            season = str(match_date.year) if match_date is not None else None

        match_records.append(
            {
                "match_key": key,
                "match_date": match_date,
                "format": fmt,
                "format_label": FORMAT_LABELS.get(fmt, fmt.upper() if fmt else None),
                "gender": detail.get("gender") or row.get("gender"),
                "coverage": detail.get("coverage") or row.get("coverage"),
                "competition": competition,
                "season": str(season) if season is not None else None,
                "stage": detail.get("stage") or row.get("stage"),
                "venue": venue_obj.get("name") or row.get("ground"),
                "venue_city": venue_obj.get("city"),
                "venue_address": venue_obj.get("venue"),
                "team1_address": team1["address"],
                "team1_name": team1["name"],
                "team2_address": team2["address"],
                "team2_name": team2["name"],
                "toss_winner_name": toss_winner,
                "toss_decision": toss_decision,
                "winner_name": result["winner_name"],
                "result_text": result_text,
                "status": result["status"],
                "margin_runs": result["margin_runs"],
                "margin_wickets": result["margin_wickets"],
                "margin_type": result["margin_type"],
                "has_scorecard": bool(score),
            }
        )

    return match_records, list(teams.values())


def flatten_innings(payload: Mapping[str, Any], matches_by_key: Mapping[str, Mapping[str, Any]]) -> list[dict]:
    """One record per innings, preferring the scorecard's richer innings block."""
    records: list[dict[str, Any]] = []

    for row in _iter_matches(payload):
        key = row.get("match")
        match = matches_by_key.get(key)
        if not key or match is None:
            continue
        detail = _detail(payload, key)
        score = _scorecard(payload, key)
        innings_list = score.get("innings") or detail.get("innings") or []

        for index, innings in enumerate(innings_list, start=1):
            number = to_int(innings.get("innings")) or index
            batting_address, batting_name = standardize_team(
                innings.get("team"),
                innings.get("name"),
            )
            # In a two-team match the bowling side is simply the other side.
            if batting_address == match["team1_address"]:
                bowling_address, bowling_name = match["team2_address"], match["team2_name"]
            elif batting_address == match["team2_address"]:
                bowling_address, bowling_name = match["team1_address"], match["team1_name"]
            else:
                bowling_address, bowling_name = None, None

            balls = overs_to_balls(innings.get("overs"))
            runs = to_int(innings.get("runs"))
            records.append(
                {
                    "match_key": key,
                    "innings_number": number,
                    "batting_team_address": batting_address,
                    "batting_team_name": batting_name,
                    "bowling_team_address": bowling_address,
                    "bowling_team_name": bowling_name,
                    "total_runs": runs,
                    "total_wickets": to_int(innings.get("wickets")),
                    "total_balls": balls,
                    "overs_display": balls_to_overs(balls),
                    "extras": to_int(innings.get("extras")),
                    "run_rate": safe_divide(runs, (balls or 0) / 6) if balls else None,
                    "is_super_over": bool(innings.get("is_super_over", False)),
                    "innings_declared": bool(innings.get("innings_declared", False)),
                    "chase_target": to_int(innings.get("chase_target")),
                }
            )
    return records


def flatten_performances(
    payload: Mapping[str, Any],
    matches_by_key: Mapping[str, Mapping[str, Any]],
) -> tuple[list[dict], list[dict], dict[str, dict]]:
    """Return ``(batting_records, bowling_records, player_records)``."""
    batting: list[dict[str, Any]] = []
    bowling: list[dict[str, Any]] = []
    players: dict[str, dict[str, Any]] = {}

    for row in _iter_matches(payload):
        key = row.get("match")
        match = matches_by_key.get(key)
        if not key or match is None:
            continue
        score = _scorecard(payload, key)
        if not score:
            continue

        for index, innings in enumerate(score.get("innings") or [], start=1):
            number = to_int(innings.get("innings")) or index
            team_address, team_name = standardize_team(innings.get("team"), innings.get("name"))
            is_super_over = bool(innings.get("is_super_over", False))

            for position, batter in enumerate(innings.get("batting") or [], start=1):
                player_address = slugify(batter.get("player")) or slugify(batter.get("name"))
                if not player_address:
                    continue
                player_name = standardize_player_name(batter.get("name"))
                players.setdefault(player_address, {"player_address": player_address, "player_name": player_name})

                dismissal = batter.get("dismissal")
                out_flag = batter.get("out")
                if out_flag is None:
                    # Derive "out" from the dismissal text when the API omits it.
                    out_flag = not (_is_missing(dismissal) or "not out" in str(dismissal).lower())
                runs = to_int(batter.get("runs"))
                balls = to_int(batter.get("balls"))
                fours = to_int(batter.get("fours"))
                sixes = to_int(batter.get("sixes"))

                batting.append(
                    {
                        "match_key": key,
                        "innings_number": number,
                        "player_address": player_address,
                        "player_name": player_name,
                        "team_address": team_address,
                        "team_name": team_name,
                        "batting_position": position,
                        "runs": runs,
                        "balls_faced": balls,
                        "fours": fours,
                        "sixes": sixes,
                        "dismissal": str(dismissal).strip() if not _is_missing(dismissal) else ("not out" if not out_flag else None),
                        "is_not_out": not bool(out_flag),
                        "is_super_over": is_super_over,
                    }
                )

            for bowler in innings.get("bowling") or []:
                player_address = slugify(bowler.get("player")) or slugify(bowler.get("name"))
                if not player_address:
                    continue
                player_name = standardize_player_name(bowler.get("name"))
                players.setdefault(player_address, {"player_address": player_address, "player_name": player_name})
                balls_bowled = overs_to_balls(bowler.get("overs"))

                bowling.append(
                    {
                        "match_key": key,
                        "innings_number": number,
                        "player_address": player_address,
                        "player_name": player_name,
                        "team_address": team_address,
                        "team_name": team_name,
                        "balls_bowled": balls_bowled,
                        "overs_display": balls_to_overs(balls_bowled),
                        "maidens": to_int(bowler.get("maidens")),
                        "runs_conceded": to_int(bowler.get("runs")),
                        "wickets": to_int(bowler.get("wickets")),
                        "wides": to_int(bowler.get("wides")),
                        "no_balls": to_int(bowler.get("no_balls")),
                        "is_super_over": is_super_over,
                    }
                )

        # Players who were named but did not bat or bowl still belong in the dimension.
        for dnb in score.get("innings") or []:
            for player in dnb.get("did_not_bat") or []:
                address = slugify(player.get("player")) or slugify(player.get("name"))
                if address:
                    players.setdefault(address, {"player_address": address, "player_name": standardize_player_name(player.get("name"))})

        for player in score.get("player_of_the_match") or detail_list(payload, key, "player_of_the_match"):
            address = slugify(player.get("player")) or slugify(player.get("name"))
            if address:
                players.setdefault(address, {"player_address": address, "player_name": standardize_player_name(player.get("name"))})

    return batting, bowling, players


def detail_list(payload: Mapping[str, Any], key: str, field: str) -> list[dict]:
    """Read a list field from the match-detail response (empty when absent)."""
    detail = _detail(payload, key)
    value = detail.get(field)
    return value if isinstance(value, list) else []


# --------------------------------------------------------------------------- #
# 6. Cleaning helpers on DataFrames
# --------------------------------------------------------------------------- #
def _trim_strings(df: pd.DataFrame, columns: Iterable[str]) -> int:
    changed = 0
    for column in columns:
        if column not in df.columns:
            continue
        before = df[column].astype("string")
        cleaned = before.str.replace(r"\s+", " ", regex=True).str.strip()
        cleaned = cleaned.replace({"": pd.NA})
        changed += int((before.fillna("__na__") != cleaned.fillna("__na__")).sum())
        df[column] = cleaned
    return changed


def _drop_duplicates(df: pd.DataFrame, subset: list[str], stats: TransformStats, table: str) -> pd.DataFrame:
    before = len(df)
    df = df.drop_duplicates(subset=subset, keep="first").reset_index(drop=True)
    removed = before - len(df)
    if removed:
        stats.duplicates_removed[table] = removed
        stats.record(table, "drop_duplicates", removed, f"duplicate rows on {', '.join(subset)}")
    return df


def _numeric_columns(df: pd.DataFrame, columns: Mapping[str, Optional[int]]) -> pd.DataFrame:
    for column, fill in columns.items():
        if column not in df.columns:
            continue
        df[column] = pd.to_numeric(df[column], errors="coerce")
        if fill is not None:
            df[column] = df[column].fillna(fill)
    return df


# --------------------------------------------------------------------------- #
# 7. Main transformation
# --------------------------------------------------------------------------- #
def transform_raw(payload: Mapping[str, Any], logger=None) -> TransformResult:
    """Flatten, clean, standardise and enrich the raw payload."""
    if logger is None:
        import logging

        logger = logging.getLogger(LOGGER_NAME)

    stats = TransformStats()

    # ---- 7.1 flatten ---------------------------------------------------- #
    listed_rows = [row for row in payload.get("matches", []) or [] if isinstance(row, dict)]
    unique_keys = {row.get("match") for row in listed_rows if row.get("match")}
    stats.raw_counts["match_rows_listed"] = len(listed_rows)
    if len(listed_rows) > len(unique_keys):
        removed = len(listed_rows) - len(unique_keys)
        stats.duplicates_removed["matches"] = removed
        stats.record(
            "matches", "drop_duplicates", removed,
            "the list endpoint repeated a match (one row per format filter); children are built once",
        )

    match_records, team_records = flatten_matches(payload)
    matches_df = pd.DataFrame(match_records)
    stats.raw_counts["matches"] = len(matches_df)

    if matches_df.empty:
        logger.warning("No usable matches in the payload - nothing to transform.")
        empty = {name: pd.DataFrame() for name in ("teams", "players", "matches", "innings", "batting", "bowling")}
        return TransformResult(frames=empty, stats=stats)

    # One canonical row per match: the list endpoint can repeat a match when the
    # run spans several format filters.
    matches_df = _drop_duplicates(matches_df, ["match_key"], stats, "matches")
    matches_by_key = matches_df.set_index("match_key", drop=False).to_dict("index")

    innings_records = flatten_innings(payload, matches_by_key)
    batting_records, bowling_records, player_records = flatten_performances(payload, matches_by_key)

    innings_df = pd.DataFrame(innings_records)
    batting_df = pd.DataFrame(batting_records)
    bowling_df = pd.DataFrame(bowling_records)
    teams_df = pd.DataFrame(team_records)
    players_df = pd.DataFrame(list(player_records.values()))

    stats.raw_counts.update(
        {
            "teams": len(teams_df),
            "players": len(players_df),
            "innings": len(innings_df),
            "batting": len(batting_df),
            "bowling": len(bowling_df),
        }
    )

    # ---- 7.2 string hygiene --------------------------------------------- #
    trimmed = 0
    trimmed += _trim_strings(matches_df, ["competition", "venue", "venue_city", "stage", "result_text", "season", "gender"])
    trimmed += _trim_strings(batting_df, ["player_name", "team_name", "dismissal"])
    trimmed += _trim_strings(bowling_df, ["player_name", "team_name"])
    trimmed += _trim_strings(innings_df, ["batting_team_name", "bowling_team_name"])
    trimmed += _trim_strings(teams_df, ["team_name"])
    trimmed += _trim_strings(players_df, ["player_name"])
    stats.record("all", "trim_whitespace", trimmed, "collapse repeated spaces and strip padding in text columns")

    # ---- 7.3 types ------------------------------------------------------ #
    matches_df["match_date"] = pd.to_datetime(matches_df["match_date"], errors="coerce")
    matches_df = _numeric_columns(matches_df, {"margin_runs": None, "margin_wickets": None})
    batting_df = _numeric_columns(batting_df, {"runs": None, "balls_faced": None, "fours": 0, "sixes": 0, "batting_position": None})
    bowling_df = _numeric_columns(bowling_df, {"balls_bowled": None, "runs_conceded": None, "wickets": 0, "maidens": 0, "wides": 0, "no_balls": 0})
    innings_df = _numeric_columns(innings_df, {"total_runs": None, "total_wickets": None, "total_balls": None, "extras": 0, "chase_target": None})

    # fours/sixes/maidens: blank means zero on a scorecard, so 0 is the correct fill
    stats.nulls_filled["batting.fours"] = int(batting_df["fours"].isna().sum()) if "fours" in batting_df else 0
    stats.record("batting", "fill_zero", stats.nulls_filled.get("batting.fours", 0), "blank fours/sixes on a scorecard means zero")
    stats.record("bowling", "fill_zero", int(bowling_df["wickets"].isna().sum()) if "wickets" in bowling_df else 0, "blank wickets on a scorecard means zero")
    stats.record("innings", "fill_zero", int(innings_df["extras"].isna().sum()) if "extras" in innings_df else 0, "blank extras means zero extras were conceded")

    # Balls faced: only infer 0 when the batter provably faced no ball.
    if not batting_df.empty:
        inferable = batting_df["balls_faced"].isna() & (batting_df["runs"].fillna(0) == 0) & (batting_df["fours"] == 0) & (batting_df["sixes"] == 0)
        batting_df.loc[inferable, "balls_faced"] = 0
        stats.record("batting", "infer_value", int(inferable.sum()), "runs=0 and no boundaries => batter faced no ball, balls_faced=0")

    # ---- 7.4 duplicates ------------------------------------------------- #
    players_df = _drop_duplicates(players_df, ["player_address"], stats, "players")
    teams_df = _drop_duplicates(teams_df, ["team_address"], stats, "teams")
    innings_df = _drop_duplicates(innings_df, ["match_key", "innings_number"], stats, "innings")
    batting_df = _drop_duplicates(batting_df, ["match_key", "innings_number", "player_address"], stats, "batting")
    bowling_df = _drop_duplicates(bowling_df, ["match_key", "innings_number", "player_address"], stats, "bowling")

    # ---- 7.5 standardised naming ---------------------------------------- #
    # A player can appear with slightly different spellings across scorecards.
    # The API address is the identity, so every row is relabelled with the one
    # canonical display name held in the players dimension.
    if not players_df.empty and "player_address" in players_df.columns:
        player_name_map = dict(zip(players_df["player_address"], players_df["player_name"]))
        for frame in (batting_df, bowling_df):
            if frame.empty or "player_address" not in frame.columns:
                continue
            mapped = frame["player_address"].map(player_name_map)
            if "player_name" in frame.columns:
                frame["player_name"] = mapped.fillna(frame["player_name"])
            else:
                frame["player_name"] = mapped
    team_name_map = dict(zip(teams_df["team_address"], teams_df["team_name"])) if not teams_df.empty else {}
    for frame, column in ((innings_df, "batting_team_name"), (innings_df, "bowling_team_name"), (batting_df, "team_name"), (bowling_df, "team_name")):
        if frame.empty or column not in frame.columns:
            continue
        address_column = column.replace("_name", "_address")
        if address_column in frame.columns:
            frame[column] = frame[address_column].map(team_name_map).fillna(frame[column])
    stats.record("teams", "standardize_names", len(teams_df), "canonical address + official display name via TEAM_ADDRESS_ALIASES / TEAM_DISPLAY_NAMES")

    # ---- 7.6 derived metrics -------------------------------------------- #
    if not batting_df.empty:
        batting_df["boundary_runs"] = 4 * batting_df["fours"].fillna(0) + 6 * batting_df["sixes"].fillna(0)
        batting_df["strike_rate"] = [
            safe_divide(r, b, 100.0) for r, b in zip(batting_df["runs"], batting_df["balls_faced"])
        ]
        batting_df["boundary_pct"] = [
            safe_divide(b, r, 100.0) for r, b in zip(batting_df["runs"], batting_df["boundary_runs"])
        ]
        stats.record("batting", "derive", len(batting_df), "strike_rate, boundary_runs, boundary_pct (zero denominators -> NULL)")

    if not bowling_df.empty:
        bowling_df["economy"] = [safe_divide(r, b, 6.0) for r, b in zip(bowling_df["runs_conceded"], bowling_df["balls_bowled"])]
        bowling_df["bowling_strike_rate"] = [safe_divide(b, w) for b, w in zip(bowling_df["balls_bowled"], bowling_df["wickets"])]
        bowling_df["bowling_average"] = [safe_divide(r, w) for r, w in zip(bowling_df["runs_conceded"], bowling_df["wickets"])]
        stats.record("bowling", "derive", len(bowling_df), "economy = runs*6/balls, strike rate = balls/wickets, average = runs/wickets")

    if not innings_df.empty:
        innings_df["run_rate"] = [safe_divide(r, b, 6.0) for r, b in zip(innings_df["total_runs"], innings_df["total_balls"])]
        stats.record("innings", "derive", len(innings_df), "run_rate from balls, not decimal overs")

    # ---- 7.7 labels and final ordering ---------------------------------- #
    if not matches_df.empty:
        matches_df["format_label"] = matches_df["format"].map(FORMAT_LABELS).fillna(matches_df["format"].str.upper())
        matches_df["venue"] = matches_df["venue"].fillna("Unknown Venue")
        matches_df["competition"] = matches_df["competition"].fillna("Unknown competition")
        matches_df["status"] = matches_df["status"].fillna("unknown")
        matches_df = matches_df.sort_values(["match_date", "match_key"], na_position="last").reset_index(drop=True)

    stats.clean_counts.update(
        {
            "matches": len(matches_df),
            "teams": len(teams_df),
            "players": len(players_df),
            "innings": len(innings_df),
            "batting": len(batting_df),
            "bowling": len(bowling_df),
        }
    )

    frames = {
        "matches": matches_df,
        "teams": teams_df,
        "players": players_df,
        "innings": innings_df,
        "batting": batting_df,
        "bowling": bowling_df,
    }
    logger.info(
        "Transformed: %s matches, %s innings, %s batting rows, %s bowling rows, %s players, %s teams",
        len(matches_df), len(innings_df), len(batting_df), len(bowling_df), len(players_df), len(teams_df),
    )
    return TransformResult(frames=frames, stats=stats)


# --------------------------------------------------------------------------- #
# 8. Persistence
# --------------------------------------------------------------------------- #
#: Column order written to ``data/processed/*.csv`` (also the load contract).
PROCESSED_FILES: dict[str, str] = {
    "matches": "matches_clean.csv",
    "players": "players_clean.csv",
    "batting": "batting_clean.csv",
    "bowling": "bowling_clean.csv",
    "innings": "innings_clean.csv",
    "teams": "teams_clean.csv",
}


def save_processed(frames: Mapping[str, pd.DataFrame], settings, logger=None) -> dict[str, int]:
    """Write the clean tables to ``data/processed/`` and return row counts."""
    from .config import Settings  # local import keeps the module import-light

    assert isinstance(settings, Settings)
    settings.processed_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, int] = {}
    for name, filename in PROCESSED_FILES.items():
        frame = frames.get(name)
        if frame is None:
            continue
        path = settings.processed_dir / filename
        frame.to_csv(path, index=False, date_format="%Y-%m-%d")
        written[filename] = len(frame)
        if logger is not None:
            logger.info("Wrote %s (%s rows)", path.name, len(frame))
    return written


def load_processed(settings, logger=None) -> dict[str, pd.DataFrame]:
    """Read the processed CSVs back (used by tests, notebooks and charts)."""
    frames: dict[str, pd.DataFrame] = {}
    for name, filename in PROCESSED_FILES.items():
        path = settings.processed_dir / filename
        if path.exists():
            frames[name] = pd.read_csv(path)
            if logger is not None:
                logger.debug("Loaded %s (%s rows)", filename, len(frames[name]))
    return frames
