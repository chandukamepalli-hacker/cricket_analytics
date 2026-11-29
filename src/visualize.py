"""Visualisation stage - three charts, generated from the clean data only.

The charts are deliberately *not* a dashboard.  They exist to make three of the
business questions readable at a glance:

1. ``top_batsmen.png``    - who accumulates runs (Query 1)
2. ``top_bowlers.png``    - who takes wickets (Query 2)
3. ``venue_analysis.png`` - which grounds score (Query 7)

Every number is computed from the transformed DataFrames (or the processed
CSVs), never typed in by hand.
"""

from __future__ import annotations

from pathlib import Path
from typing import Mapping, Optional

import matplotlib

matplotlib.use("Agg")  # headless: no display needed on a server or in CI

import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

LOGGER_NAME = "cricket_etl.visualize"

PALETTE = {
    "batting": "#1f6f8b",
    "bowling": "#b23a48",
    "venue": "#3d5a80",
    "grid": "#d9d9d9",
    "text": "#222222",
}


def _without_super_overs(frame: Optional[pd.DataFrame]) -> Optional[pd.DataFrame]:
    """Drop super-over rows when the flag exists (keeps the charts honest)."""
    if frame is None or frame.empty:
        return frame
    if "is_super_over" in frame.columns:
        return frame[~frame["is_super_over"].astype(bool)]
    return frame


def _style(ax, title: str, xlabel: str, ylabel: str) -> None:
    ax.set_title(title, fontsize=13, fontweight="bold", color=PALETTE["text"], pad=12)
    ax.set_xlabel(xlabel, fontsize=10, color=PALETTE["text"])
    ax.set_ylabel(ylabel, fontsize=10, color=PALETTE["text"])
    ax.grid(axis="x", linestyle="--", linewidth=0.6, color=PALETTE["grid"], alpha=0.9)
    ax.set_axisbelow(True)
    for spine in ("top", "right"):
        ax.spines[spine].set_visible(False)
    ax.tick_params(labelsize=9)


def plot_top_batsmen(batting: pd.DataFrame, output: Path, top_n: int = 10) -> Optional[Path]:
    """Horizontal bar chart: the top run-scorers."""
    if batting is None or batting.empty:
        return None
    batting = _without_super_overs(batting)
    frame = (
        batting.groupby("player_name", dropna=False)["runs"]
        .sum()
        .sort_values(ascending=False)
        .head(top_n)
        .sort_values()
    )
    if frame.empty:
        return None

    figure, ax = plt.subplots(figsize=(9, 5.5))
    bars = ax.barh(frame.index, frame.values, color=PALETTE["batting"], height=0.68)
    for bar, value in zip(bars, frame.values):
        ax.text(bar.get_width() + max(frame.values) * 0.01, bar.get_y() + bar.get_height() / 2,
                f"{int(value)}", va="center", fontsize=9, color=PALETTE["text"])
    _style(ax, f"Top {len(frame)} run-scorers", "Runs", "")
    ax.margins(x=0.12)
    figure.tight_layout()
    output.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(output, dpi=150)
    plt.close(figure)
    return output


def plot_top_bowlers(bowling: pd.DataFrame, output: Path, top_n: int = 10) -> Optional[Path]:
    """Horizontal bar chart: the top wicket-takers, with economy annotated."""
    if bowling is None or bowling.empty:
        return None
    bowling = _without_super_overs(bowling)
    grouped = bowling.groupby("player_name", dropna=False).agg(
        wickets=("wickets", "sum"),
        balls=("balls_bowled", "sum"),
        runs=("runs_conceded", "sum"),
    )
    grouped = grouped.sort_values(["wickets", "runs"], ascending=[False, True]).head(top_n).sort_values("wickets")
    if grouped.empty:
        return None
    grouped["economy"] = (6.0 * grouped["runs"] / grouped["balls"].where(grouped["balls"] > 0)).round(2)

    figure, ax = plt.subplots(figsize=(9, 5.5))
    bars = ax.barh(grouped.index, grouped["wickets"], color=PALETTE["bowling"], height=0.68)
    for bar, (_, row) in zip(bars, grouped.iterrows()):
        economy = "" if pd.isna(row["economy"]) else f"  (econ {row['economy']})"
        ax.text(bar.get_width() + max(grouped["wickets"].max(), 1) * 0.02, bar.get_y() + bar.get_height() / 2,
                f"{int(row['wickets'])}{economy}", va="center", fontsize=9, color=PALETTE["text"])
    _style(ax, f"Top {len(grouped)} wicket-takers", "Wickets", "")
    ax.margins(x=0.18)
    figure.tight_layout()
    output.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(output, dpi=150)
    plt.close(figure)
    return output


def plot_venue_analysis(innings: pd.DataFrame, matches: pd.DataFrame, output: Path, top_n: int = 10) -> Optional[Path]:
    """Grouped bars: average and highest innings score per ground."""
    if innings is None or innings.empty or matches is None or matches.empty:
        return None
    innings = _without_super_overs(innings)
    merged = innings.merge(matches[["match_key", "venue"]], on="match_key", how="left")
    grouped = merged.groupby("venue").agg(
        innings=("total_runs", "size"),
        average=("total_runs", "mean"),
        highest=("total_runs", "max"),
    )
    grouped = grouped[grouped["innings"] >= 2].sort_values("average", ascending=False).head(top_n)
    if grouped.empty:
        return None
    grouped = grouped.sort_values("average")

    figure, ax = plt.subplots(figsize=(10, 6))
    positions = range(len(grouped))
    ax.barh([p + 0.2 for p in positions], grouped["average"], height=0.4, color=PALETTE["venue"], label="Average innings score")
    ax.barh([p - 0.2 for p in positions], grouped["highest"], height=0.4, color="#98c1d9", label="Highest innings")
    ax.set_yticks(list(positions))
    ax.set_yticklabels(grouped.index, fontsize=9)
    for position, (average, highest) in enumerate(zip(grouped["average"], grouped["highest"])):
        ax.text(average + 1, position + 0.2, f"{average:.0f}", va="center", fontsize=8)
        ax.text(highest + 1, position - 0.2, f"{int(highest)}", va="center", fontsize=8)
    _style(ax, "Venue scoring pattern (grounds with 2+ innings)", "Runs", "")
    ax.legend(frameon=False, fontsize=9, loc="lower right")
    ax.margins(x=0.12)
    figure.tight_layout()
    output.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(output, dpi=150)
    plt.close(figure)
    return output


def create_all(frames: Mapping[str, pd.DataFrame], viz_dir: Path, logger=None) -> dict[str, Optional[Path]]:
    """Generate every chart; a missing input is skipped, never faked."""
    outputs: dict[str, Optional[Path]] = {}
    targets = (
        ("top_batsmen.png", lambda path: plot_top_batsmen(frames.get("batting"), path)),
        ("top_bowlers.png", lambda path: plot_top_bowlers(frames.get("bowling"), path)),
        ("venue_analysis.png", lambda path: plot_venue_analysis(frames.get("innings"), frames.get("matches"), path)),
    )
    for filename, builder in targets:
        path = viz_dir / filename
        try:
            result = builder(path)
        except Exception as exc:  # noqa: BLE001 - a chart must never kill the pipeline
            if logger is not None:
                logger.warning("Could not build %s: %s", filename, exc)
            result = None
        outputs[filename] = result
        if logger is not None and result is not None:
            logger.info("Wrote chart %s", result)
    return outputs
