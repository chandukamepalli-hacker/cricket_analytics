"""Validation stage - a reusable, testable data-quality system.

Checks are grouped the way the assignment asks for:

* **completeness** - required values present (match id, date, teams, player, runs, balls)
* **uniqueness**   - duplicate matches, duplicate performance rows, duplicate players
* **validity**     - negative runs/balls, impossible wickets, future or pre-1877 dates
* **consistency**  - derived strike rates / economies / run rates recomputed and compared
* **relationships**- every foreign key resolves, batting belongs to a real innings,
                     team totals agree with innings totals
* **cricket rules**- boundary runs cannot exceed total runs, a boundary needs at least
                     one ball, no bowler bowls more than the format allows, wickets <= 10

Records are classified, never blindly deleted:

``error``     an impossible value -> the row is dropped and the drop is reported
``warning``   unusual but legal cricket -> the row is **kept** and flagged ``is_suspicious``
``info``      a note about the dataset -> nothing is changed

That distinction matters: a batter can score runs off a no-ball without facing a
legal delivery (``runs > 0`` with ``balls = 0``), which is unusual but perfectly
valid, so it is a warning, not an error.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any, Iterable, Mapping, Optional

import pandas as pd

from .transform import TransformStats

LOGGER_NAME = "cricket_etl.validate"

#: Maximum legal balls per bowler by format (T20/T20I: 4 overs, ODI: 10 overs).
MAX_BALLS_PER_BOWLER: dict[str, int] = {"t20": 24, "t20i": 24, "odi": 60, "one-day": 60, "test": 600, "multi-day": 600}

#: Tables that take part in validation, with their identifying columns.
TABLE_ID_COLUMNS: dict[str, list[str]] = {
    "teams": ["team_address"],
    "players": ["player_address"],
    "matches": ["match_key"],
    "innings": ["match_key", "innings_number"],
    "batting": ["match_key", "innings_number", "player_address"],
    "bowling": ["match_key", "innings_number", "player_address"],
}


# --------------------------------------------------------------------------- #
# Report containers
# --------------------------------------------------------------------------- #
@dataclass
class CheckResult:
    """Outcome of one check."""

    table: str
    check: str
    severity: str
    description: str
    action: str
    failed_rows: int = 0
    failed_ids: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.failed_rows == 0


@dataclass
class TableReport:
    """Per-table quality summary."""

    name: str
    total_records: int = 0
    valid_records: int = 0
    invalid_records: int = 0
    suspicious_records: int = 0
    duplicates_removed: int = 0
    missing_by_column: dict[str, dict[str, float]] = field(default_factory=dict)


@dataclass
class ValidationReport:
    """Full data-quality report for one pipeline run."""

    generated_at: str
    source: str
    tables: dict[str, TableReport] = field(default_factory=dict)
    checks: list[CheckResult] = field(default_factory=list)
    raw_vs_clean: dict[str, Any] = field(default_factory=dict)
    cleaning_actions: list[dict[str, Any]] = field(default_factory=list)

    # -- derived summaries -------------------------------------------------- #
    @property
    def total_checks(self) -> int:
        return len(self.checks)

    @property
    def failed_checks(self) -> list[CheckResult]:
        return [c for c in self.checks if not c.passed]

    @property
    def error_checks(self) -> list[CheckResult]:
        return [c for c in self.checks if c.severity == "error" and not c.passed]

    @property
    def warning_checks(self) -> list[CheckResult]:
        return [c for c in self.checks if c.severity == "warning" and not c.passed]

    def summary(self) -> dict[str, Any]:
        total_records = sum(t.total_records for t in self.tables.values())
        invalid = sum(t.invalid_records for t in self.tables.values())
        suspicious = sum(t.suspicious_records for t in self.tables.values())
        duplicates = sum(t.duplicates_removed for t in self.tables.values())
        return {
            "tables_checked": len(self.tables),
            "total_records": total_records,
            "valid_records": total_records - invalid,
            "invalid_records": invalid,
            "suspicious_records": suspicious,
            "duplicates_removed": duplicates,
            "checks_run": self.total_checks,
            "checks_failed": len(self.failed_checks),
            "errors": len(self.error_checks),
            "warnings": len(self.warning_checks),
        }

    def as_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "source": self.source,
            "summary": self.summary(),
            "tables": {name: asdict(table) for name, table in self.tables.items()},
            "checks": [asdict(check) for check in self.checks],
            "raw_vs_clean": self.raw_vs_clean,
            "cleaning_actions": self.cleaning_actions,
        }

    # -- rendering ---------------------------------------------------------- #
    def to_text(self) -> str:
        summary = self.summary()
        lines: list[str] = []
        lines.append("=" * 78)
        lines.append("DATA QUALITY REPORT".center(78))
        lines.append("=" * 78)
        lines.append(f"Generated : {self.generated_at}")
        lines.append(f"Source    : {self.source}")
        lines.append("")
        lines.append("SUMMARY")
        lines.append("-" * 78)
        for key, value in summary.items():
            lines.append(f"  {key:<22}: {value}")
        lines.append("")
        lines.append("RECORDS BY TABLE")
        lines.append("-" * 78)
        header = f"  {'table':<10}{'total':>8}{'valid':>8}{'invalid':>9}{'suspicious':>12}{'dupes':>8}"
        lines.append(header)
        for name, table in self.tables.items():
            lines.append(
                f"  {name:<10}{table.total_records:>8}{table.valid_records:>8}"
                f"{table.invalid_records:>9}{table.suspicious_records:>12}{table.duplicates_removed:>8}"
            )
        lines.append("")
        lines.append("MISSING VALUES BY COLUMN (only columns with gaps)")
        lines.append("-" * 78)
        any_missing = False
        for name, table in self.tables.items():
            gaps = {col: stats for col, stats in table.missing_by_column.items() if stats["count"] > 0}
            if not gaps:
                continue
            any_missing = True
            lines.append(f"  [{name}]")
            for column, stats in gaps.items():
                lines.append(f"    {column:<26} {int(stats['count']):>6} rows  ({stats['pct']:.1f}%)")
        if not any_missing:
            lines.append("  none")
        lines.append("")
        lines.append("CHECKS")
        lines.append("-" * 78)
        for check in self.checks:
            status = "PASS" if check.passed else "FAIL"
            lines.append(f"  [{status}] {check.severity:<7} {check.table:<13} {check.check:<38} {check.failed_rows:>5} rows")
            if not check.passed:
                sample = ", ".join(check.failed_ids[:5])
                lines.append(f"           -> {check.description}")
                if sample:
                    lines.append(f"           -> examples: {sample}")
                lines.append(f"           -> action: {check.action}")
        lines.append("")
        lines.append("CLEANING ACTIONS PERFORMED")
        lines.append("-" * 78)
        if self.cleaning_actions:
            for action in self.cleaning_actions:
                lines.append(
                    f"  {action['table']:<10} {action['action']:<18} {action['rows']:>6} rows  {action['reason']}"
                )
        else:
            lines.append("  none")
        lines.append("")
        lines.append("RAW VS CLEAN")
        lines.append("-" * 78)
        raw = self.raw_vs_clean.get("raw_counts", {})
        clean = self.raw_vs_clean.get("clean_counts", {})
        for table in sorted(set(raw) | set(clean)):
            lines.append(f"  {table:<10} raw={raw.get(table, 0):>6}  clean={clean.get(table, 0):>6}")
        lines.append("")
        return "\n".join(lines)

    def save(self, json_path, text_path=None, logger=None) -> None:
        json_path.parent.mkdir(parents=True, exist_ok=True)
        with open(json_path, "w", encoding="utf-8") as handle:
            json.dump(self.as_dict(), handle, indent=2, default=str)
        if text_path is not None:
            text_path.parent.mkdir(parents=True, exist_ok=True)
            with open(text_path, "w", encoding="utf-8") as handle:
                handle.write(self.to_text())
        if logger is not None:
            logger.info("Validation report written to %s", json_path)


# --------------------------------------------------------------------------- #
# Checker
# --------------------------------------------------------------------------- #
class TableChecker:
    """Accumulates checks for one table and tracks which rows are invalid."""

    def __init__(self, frame: pd.DataFrame, table: str) -> None:
        self.table = table
        self.frame = frame
        self.checks: list[CheckResult] = []
        self.invalid = pd.Series(False, index=frame.index, dtype=bool)
        self.suspicious = pd.Series(False, index=frame.index, dtype=bool)

    # -- helpers ------------------------------------------------------------ #
    def _ids(self, mask: pd.Series, limit: int = 10) -> list[str]:
        if self.frame.empty or not mask.any():
            return []
        columns = [c for c in TABLE_ID_COLUMNS.get(self.table, []) if c in self.frame.columns]
        rows = self.frame.loc[mask, columns] if columns else self.frame.loc[mask]
        ids: list[str] = []
        for _, row in rows.head(limit).iterrows():
            ids.append("|".join(str(value) for value in row.values) if columns else "row")
        return ids

    def check(
        self,
        name: str,
        mask: Optional[pd.Series],
        severity: str,
        description: str,
        action: str,
    ) -> None:
        if mask is None:
            mask = pd.Series(False, index=self.frame.index, dtype=bool)
        mask = mask.reindex(self.frame.index, fill_value=False).fillna(False).astype(bool)
        failed = int(mask.sum())
        self.checks.append(
            CheckResult(
                table=self.table,
                check=name,
                severity=severity,
                description=description,
                action=action,
                failed_rows=failed,
                failed_ids=self._ids(mask),
            )
        )
        if failed:
            if severity == "error":
                self.invalid |= mask
            elif severity == "warning":
                self.suspicious |= mask


def _series(frame: pd.DataFrame, column: str) -> pd.Series:
    if column in frame.columns:
        return frame[column]
    return pd.Series([None] * len(frame), index=frame.index, dtype=object)


def _dupe_mask(frame: pd.DataFrame, subset: Iterable[str]) -> pd.Series:
    subset = [c for c in subset if c in frame.columns]
    if frame.empty or not subset:
        return pd.Series(False, index=frame.index, dtype=bool)
    return frame.duplicated(subset=subset, keep="first")


# --------------------------------------------------------------------------- #
# Per-table checks
# --------------------------------------------------------------------------- #
def _check_matches(df: pd.DataFrame) -> TableChecker:
    checker = TableChecker(df, "matches")
    today = pd.Timestamp(date.today())

    checker.check("match_id present", _series(df, "match_key").isna(), "error",
                  "A match without its API address cannot be referenced by any child row.",
                  "row dropped")
    checker.check("match_date present", _series(df, "match_date").isna(), "error",
                  "Date is the primary axis of every season and venue analysis.",
                  "row dropped")
    dates = pd.to_datetime(_series(df, "match_date"), errors="coerce")
    checker.check("match_date after 1877", dates < pd.Timestamp("1877-01-01"), "error",
                  "Cricket's first Test was played in 1877; an earlier date is a parsing error.",
                  "row dropped")
    checker.check("match_date not in the future", dates > today, "warning",
                  "Future dates usually mean a timezone or format mix-up in the source.",
                  "kept and flagged is_suspicious")
    checker.check("both teams present",
                  _series(df, "team1_address").isna() | _series(df, "team2_address").isna(), "error",
                  "A match needs two sides to be meaningful.", "row dropped")
    checker.check("two distinct teams",
                  _series(df, "team1_address") == _series(df, "team2_address"), "error",
                  "A side cannot play itself in a recorded match.", "row dropped")
    checker.check("venue present", _series(df, "venue").isna() | (_series(df, "venue") == "Unknown Venue"), "info",
                  "Venue is missing in the source; the transform labels it 'Unknown Venue' so it never breaks a join.",
                  "labelled 'Unknown Venue'")
    checker.check("winner present for completed matches",
                  (_series(df, "status") == "completed") & _series(df, "winner_name").isna(), "warning",
                  "A completed match should name a winner; if it does not, the result text could not be parsed.",
                  "kept and flagged is_suspicious")
    checker.check("duplicate match_id", _dupe_mask(df, ["match_key"]), "error",
                  "One row per match keeps every aggregate (matches played, wins) correct.",
                  "duplicate dropped by the transform stage")

    return checker


def _check_batting(df: pd.DataFrame) -> TableChecker:
    checker = TableChecker(df, "batting")
    runs = pd.to_numeric(_series(df, "runs"), errors="coerce")
    balls = pd.to_numeric(_series(df, "balls_faced"), errors="coerce")
    fours = pd.to_numeric(_series(df, "fours"), errors="coerce").fillna(0)
    sixes = pd.to_numeric(_series(df, "sixes"), errors="coerce").fillna(0)

    checker.check("player present", _series(df, "player_address").isna(), "error",
                  "A batting line without a player cannot be attributed.", "row dropped")
    checker.check("team present", _series(df, "team_address").isna(), "error",
                  "Team is needed for every per-team aggregate.", "row dropped")
    checker.check("runs present", runs.isna(), "error",
                  "Runs is the base measure of the batting table.", "row dropped")
    checker.check("balls_faced present", balls.isna(), "warning",
                  "Without balls faced a strike rate cannot be computed; the row is kept and the metric is NULL.",
                  "kept, strike_rate = NULL")
    checker.check("runs not negative", runs < 0, "error",
                  "Negative runs are impossible and would corrupt every SUM.", "row dropped")
    checker.check("balls_faced not negative", balls < 0, "error",
                  "Negative balls are impossible.", "row dropped")
    checker.check("fours/sixes not negative", (fours < 0) | (sixes < 0), "error",
                  "Boundary counts cannot be negative.", "row dropped")
    boundary_runs = 4 * fours + 6 * sixes
    checker.check("boundary runs do not exceed total runs", boundary_runs > runs.fillna(0), "error",
                  "4*fours + 6*sixes can never be larger than the batter's total.", "row dropped")
    checker.check("boundaries need at least one ball", balls.notna() & (balls < (fours + sixes)), "warning",
                  "Each four or six consumes at least one delivery; a lower ball count suggests a source error.",
                  "kept and flagged is_suspicious")
    checker.check("runs without a legal ball", (runs.fillna(0) > 0) & (balls == 0), "warning",
                  "Legal in cricket: runs can come off a no-ball without facing a legal delivery.",
                  "kept and flagged is_suspicious")
    recomputed = [None if (b is None or pd.isna(b) or b == 0 or r is None or pd.isna(r)) else round(float(r) / float(b) * 100, 2)
                  for r, b in zip(runs, balls)]
    reported = pd.to_numeric(_series(df, "strike_rate"), errors="coerce")
    mismatch = pd.Series(
        [rep is not None and not pd.isna(rep) and rec is not None and abs(float(rep) - rec) > 0.01
         for rep, rec in zip(reported, recomputed)],
        index=df.index, dtype=bool,
    )
    checker.check("strike_rate is consistent", mismatch, "error",
                  "Derived metrics must equal their formula: runs / balls * 100.", "row dropped")
    checker.check("batting_position valid", pd.to_numeric(_series(df, "batting_position"), errors="coerce") < 1, "warning",
                  "A batting position starts at 1.", "kept and flagged is_suspicious")
    checker.check("duplicate performance row", _dupe_mask(df, ["match_key", "innings_number", "player_address"]), "error",
                  "A batter appears once per innings; duplicates would double-count runs.", "duplicate dropped by the transform stage")
    return checker


def _check_bowling(df: pd.DataFrame) -> TableChecker:
    checker = TableChecker(df, "bowling")
    balls = pd.to_numeric(_series(df, "balls_bowled"), errors="coerce")
    runs = pd.to_numeric(_series(df, "runs_conceded"), errors="coerce")
    wickets = pd.to_numeric(_series(df, "wickets"), errors="coerce")

    checker.check("player present", _series(df, "player_address").isna(), "error",
                  "A bowling line without a player cannot be attributed.", "row dropped")
    checker.check("balls_bowled present", balls.isna(), "error",
                  "Balls bowled is the denominator of economy; without it the row is unusable.",
                  "row dropped")
    checker.check("runs_conceded present", runs.isna(), "error",
                  "Runs conceded is required for economy.", "row dropped")
    checker.check("balls_bowled not negative", balls < 0, "error", "Negative balls are impossible.", "row dropped")
    checker.check("runs_conceded not negative", runs < 0, "error", "Negative runs are impossible.", "row dropped")
    checker.check("wickets within 0-10", (wickets < 0) | (wickets > 10), "error",
                  "A bowler cannot take more than 10 wickets in an innings.", "row dropped")
    checker.check("overs converted correctly", balls % 1 != 0, "error",
                  "Balls bowled must be a whole number after converting overs (4.5 overs = 29 balls).",
                  "row dropped")
    # Format-aware over limits need the match format, joined in validate_dataset().
    checker.check("duplicate performance row", _dupe_mask(df, ["match_key", "innings_number", "player_address"]), "error",
                  "A bowler appears once per innings.", "duplicate dropped by the transform stage")
    return checker


def _check_innings(df: pd.DataFrame) -> TableChecker:
    checker = TableChecker(df, "innings")
    runs = pd.to_numeric(_series(df, "total_runs"), errors="coerce")
    wickets = pd.to_numeric(_series(df, "total_wickets"), errors="coerce")
    balls = pd.to_numeric(_series(df, "total_balls"), errors="coerce")
    extras = pd.to_numeric(_series(df, "extras"), errors="coerce")

    checker.check("innings_number valid", pd.to_numeric(_series(df, "innings_number"), errors="coerce") < 1, "error",
                  "Innings numbers start at 1.", "row dropped")
    checker.check("batting team present", _series(df, "batting_team_address").isna(), "error",
                  "An innings must belong to a batting side.", "row dropped")
    checker.check("total_runs present", runs.isna(), "error", "Team total is the core innings measure.", "row dropped")
    checker.check("total_runs not negative", runs < 0, "error", "A team total cannot be negative.", "row dropped")
    checker.check("total_wickets within 0-10", (wickets < 0) | (wickets > 10), "error",
                  "An innings has at most 10 wickets.", "row dropped")
    checker.check("total_balls not negative", balls < 0, "error", "Negative balls are impossible.", "row dropped")
    checker.check("extras not negative", extras < 0, "error", "Extras cannot be negative.", "row dropped")
    checker.check("total_balls present", balls.isna(), "warning",
                  "Without balls the run rate cannot be computed.", "kept, run_rate = NULL")
    recomputed = [None if (b is None or pd.isna(b) or b == 0 or r is None or pd.isna(r)) else round(float(r) * 6 / float(b), 2)
                  for r, b in zip(runs, balls)]
    reported = pd.to_numeric(_series(df, "run_rate"), errors="coerce")
    mismatch = pd.Series(
        [rep is not None and not pd.isna(rep) and rec is not None and abs(float(rep) - rec) > 0.05
         for rep, rec in zip(reported, recomputed)],
        index=df.index, dtype=bool,
    )
    checker.check("run_rate is consistent", mismatch, "error",
                  "run_rate must equal runs / (balls/6).", "row dropped")
    checker.check("duplicate innings", _dupe_mask(df, ["match_key", "innings_number"]), "error",
                  "One row per innings.", "duplicate dropped by the transform stage")
    return checker


def _check_players(df: pd.DataFrame) -> TableChecker:
    checker = TableChecker(df, "players")
    checker.check("player_name present", _series(df, "player_name").isna(), "error",
                  "The player dimension must be readable.", "row dropped")
    checker.check("duplicate player_id", _dupe_mask(df, ["player_address"]), "error",
                  "One row per player keeps career aggregates correct.", "duplicate dropped by the transform stage")
    return checker


def _check_teams(df: pd.DataFrame) -> TableChecker:
    checker = TableChecker(df, "teams")
    checker.check("team_name present", _series(df, "team_name").isna(), "error",
                  "The team dimension must be readable.", "row dropped")
    checker.check("duplicate team_id", _dupe_mask(df, ["team_address"]), "error",
                  "One row per side keeps win percentages correct.", "duplicate dropped by the transform stage")
    checker.check("team_name unique", _dupe_mask(df, ["team_name"]), "error",
                  "Two addresses mapping to one display name would split or double a team's record.",
                  "duplicate dropped by the transform stage")
    return checker


# --------------------------------------------------------------------------- #
# Relationship + cross-table checks
# --------------------------------------------------------------------------- #
def _relationship_checks(frames: Mapping[str, pd.DataFrame]) -> list[CheckResult]:
    checks: list[CheckResult] = []
    matches = frames.get("matches", pd.DataFrame())
    players = frames.get("players", pd.DataFrame())
    teams = frames.get("teams", pd.DataFrame())
    batting = frames.get("batting", pd.DataFrame())
    bowling = frames.get("bowling", pd.DataFrame())
    innings = frames.get("innings", pd.DataFrame())

    team_ids = set(teams.get("team_address", pd.Series(dtype=object)).dropna())
    player_ids = set(players.get("player_address", pd.Series(dtype=object)).dropna())
    match_ids = set(matches.get("match_key", pd.Series(dtype=object)).dropna())

    def add(table: str, name: str, mask: Optional[pd.Series], severity: str, description: str, action: str) -> None:
        if mask is None:
            return
        mask = mask.fillna(False).astype(bool)
        checks.append(CheckResult(table=table, check=name, severity=severity, description=description,
                                  action=action, failed_rows=int(mask.sum())))

    if not matches.empty:
        add("relationships", "matches.team1 resolves", ~matches["team1_address"].isin(team_ids), "error",
            "Every match side must exist in the teams dimension.", "row dropped")
        add("relationships", "matches.team2 resolves", ~matches["team2_address"].isin(team_ids), "error",
            "Every match side must exist in the teams dimension.", "row dropped")

    if not batting.empty:
        add("relationships", "batting.match resolves", ~batting["match_key"].isin(match_ids), "error",
            "Batting rows must reference a loaded match.", "orphan row dropped")
        add("relationships", "batting.player resolves", ~batting["player_address"].isin(player_ids), "error",
            "Every batting row must reference a known player.", "orphan row dropped")
        add("relationships", "batting.team resolves", ~batting["team_address"].isin(team_ids), "error",
            "Every batting row must reference a known team.", "orphan row dropped")
        innings_keys = set(zip(innings.get("match_key", []), innings.get("innings_number", [])))
        if innings_keys:
            missing_innings = pd.Series(
                [(m, n) not in innings_keys for m, n in zip(batting["match_key"], batting["innings_number"])],
                index=batting.index,
            )
            add("relationships", "batting belongs to a real innings", missing_innings, "warning",
                "A batting line whose innings has no total suggests the two endpoints disagree.",
                "kept and flagged is_suspicious")

    if not bowling.empty:
        add("relationships", "bowling.match resolves", ~bowling["match_key"].isin(match_ids), "error",
            "Bowling rows must reference a loaded match.", "orphan row dropped")
        add("relationships", "bowling.player resolves", ~bowling["player_address"].isin(player_ids), "error",
            "Every bowling row must reference a known player.", "orphan row dropped")
        add("relationships", "bowling.team resolves", ~bowling["team_address"].isin(team_ids), "error",
            "Every bowling row must reference a known team.", "orphan row dropped")

    if not innings.empty:
        add("relationships", "innings.match resolves", ~innings["match_key"].isin(match_ids), "error",
            "Innings must reference a loaded match.", "orphan row dropped")
        add("relationships", "innings.batting_team resolves", ~innings["batting_team_address"].isin(team_ids), "error",
            "Innings must reference a known batting side.", "orphan row dropped")

    # Batting + extras should reconstruct the innings total.
    if not batting.empty and not innings.empty:
        scored = (
            batting.groupby(["match_key", "innings_number"], dropna=False)["runs"]
            .sum()
            .reset_index()
            .rename(columns={"runs": "batting_runs"})
        )
        merged = innings.merge(scored, on=["match_key", "innings_number"], how="left")
        merged["batting_runs"] = merged["batting_runs"].fillna(0)
        merged["expected"] = merged["batting_runs"] + merged["extras"].fillna(0)
        tolerance = 1  # sources occasionally round a total by one run
        mismatch = (merged["expected"] - merged["total_runs"].fillna(0)).abs() > tolerance
        add("relationships", "innings total matches batting sum", mismatch, "warning",
            "Sum(batting runs) + extras should equal the innings total; a gap means the scorecard and the innings summary disagree.",
            "kept and flagged is_suspicious")

    return checks


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def _missing_by_column(frame: pd.DataFrame) -> dict[str, dict[str, float]]:
    result: dict[str, dict[str, float]] = {}
    if frame.empty:
        return result
    total = len(frame)
    for column in frame.columns:
        count = int(frame[column].isna().sum())
        result[column] = {"count": count, "pct": round(count / total * 100, 2) if total else 0.0}
    return result


def validate_dataset(
    frames: Mapping[str, pd.DataFrame],
    stats: Optional[TransformStats] = None,
    source: str = "unknown",
) -> tuple[Mapping[str, pd.DataFrame], ValidationReport]:
    """Run every check, drop impossible rows, flag unusual ones.

    Returns the cleaned frames (with an ``is_suspicious`` column where relevant)
    and the report.
    """
    frames = {name: (frame.copy() if isinstance(frame, pd.DataFrame) else pd.DataFrame()) for name, frame in frames.items()}
    checkers = {
        "matches": _check_matches(frames["matches"]) if not frames["matches"].empty else None,
        "innings": _check_innings(frames["innings"]) if not frames["innings"].empty else None,
        "batting": _check_batting(frames["batting"]) if not frames["batting"].empty else None,
        "bowling": _check_bowling(frames["bowling"]) if not frames["bowling"].empty else None,
        "players": _check_players(frames["players"]) if not frames["players"].empty else None,
        "teams": _check_teams(frames["teams"]) if not frames["teams"].empty else None,
    }

    # Format-aware over limit for bowlers (needs the match format).
    if checkers["bowling"] is not None and not frames["matches"].empty:
        format_map = dict(zip(frames["matches"]["match_key"], frames["matches"]["format"]))
        bowling = frames["bowling"]
        limits = bowling["match_key"].map(format_map).map(lambda f: MAX_BALLS_PER_BOWLER.get(str(f), 600))
        over_limit = bowling["balls_bowled"].fillna(0) > limits.fillna(600)
        checkers["bowling"].check(
            "balls_bowled within format limit", over_limit, "warning",
            "A bowler cannot bowl more overs than the format allows (T20: 4, ODI: 10).",
            "kept and flagged is_suspicious",
        )

    checks: list[CheckResult] = []
    tables: dict[str, TableReport] = {}
    for name, checker in checkers.items():
        if checker is None:
            continue
        checks.extend(checker.checks)
        frame = frames[name]
        invalid = int(checker.invalid.sum())
        tables[name] = TableReport(
            name=name,
            total_records=len(frame),
            valid_records=len(frame) - invalid,
            invalid_records=invalid,
            suspicious_records=int(checker.suspicious.sum()),
            duplicates_removed=int(stats.duplicates_removed.get(name, 0)) if stats else 0,
            missing_by_column=_missing_by_column(frame),
        )
        # Drop impossible rows and flag the unusual-but-legal ones.
        if invalid:
            frames[name] = frame.loc[~checker.invalid].reset_index(drop=True)
        if checker.suspicious.any() and "is_suspicious" not in frames[name].columns:
            frames[name]["is_suspicious"] = checker.suspicious.reindex(frames[name].index).fillna(False).astype(bool)
        elif "is_suspicious" not in frames[name].columns and not frames[name].empty:
            frames[name]["is_suspicious"] = False

    checks.extend(_relationship_checks(frames))

    # Orphan rows flagged by the relationship checks are removed here.
    frames = _drop_orphans(frames, checks)

    report = ValidationReport(
        generated_at=pd.Timestamp.now().isoformat(timespec="seconds"),
        source=source,
        tables=tables,
        checks=checks,
        raw_vs_clean={
            "raw_counts": dict(stats.raw_counts) if stats else {},
            "clean_counts": {name: len(frame) for name, frame in frames.items()},
        },
        cleaning_actions=list(stats.actions) if stats else [],
    )
    return frames, report


def _drop_orphans(frames: Mapping[str, pd.DataFrame], checks: list[CheckResult]) -> dict[str, pd.DataFrame]:
    """Remove child rows whose parent key is missing (enforces referential integrity)."""
    frames = dict(frames)
    match_ids = set(frames["matches"].get("match_key", pd.Series(dtype=object)).dropna())
    team_ids = set(frames["teams"].get("team_address", pd.Series(dtype=object)).dropna())
    player_ids = set(frames["players"].get("player_address", pd.Series(dtype=object)).dropna())

    def keep(frame: pd.DataFrame, column: str, valid: set) -> pd.DataFrame:
        if frame.empty or column not in frame.columns:
            return frame
        return frame.loc[frame[column].isin(valid)].reset_index(drop=True)

    if "matches" in frames and not frames["matches"].empty:
        matches = frames["matches"]
        mask = matches["team1_address"].isin(team_ids) & matches["team2_address"].isin(team_ids)
        frames["matches"] = matches.loc[mask].reset_index(drop=True)

    for table in ("batting", "bowling"):
        frame = frames.get(table)
        if frame is None or frame.empty:
            continue
        frame = keep(frame, "match_key", match_ids)
        frame = keep(frame, "player_address", player_ids)
        frame = keep(frame, "team_address", team_ids)
        frames[table] = frame

    innings = frames.get("innings")
    if innings is not None and not innings.empty:
        innings = keep(innings, "match_key", match_ids)
        innings = keep(innings, "batting_team_address", team_ids)
        frames["innings"] = innings

    return frames
