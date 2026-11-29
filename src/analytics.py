"""Analytics stage - execute ``sql/business_queries.sql`` and print the results.

The SQL file is the single source of truth: this module only parses it, runs each
documented block and renders the output.  That way the queries you submit and
the queries the pipeline runs can never drift apart.

Usage
-----
    python -m src.pipeline --run-queries --skip-extract --skip-load
    python -c "from src.analytics import run_business_queries; run_business_queries(...)"
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

LOGGER_NAME = "cricket_etl.analytics"

QUERY_MARKER = re.compile(r"^--\s*====\s*QUERY\s+(\d+)\s*:\s*(.+?)\s*$")


@dataclass
class QueryBlock:
    """One documented query from the SQL file."""

    number: int
    title: str
    header: list[str] = field(default_factory=list)
    sql: str = ""


@dataclass
class QueryResult:
    number: int
    title: str
    columns: list[str] = field(default_factory=list)
    rows: list[tuple] = field(default_factory=list)
    error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.error is None


def parse_queries(sql_text: str) -> list[QueryBlock]:
    """Split the SQL file into blocks delimited by ``-- ==== QUERY n: title``."""
    blocks: list[QueryBlock] = []
    current: Optional[QueryBlock] = None
    sql_lines: list[str] = []

    def flush() -> None:
        nonlocal sql_lines
        if current is not None:
            current.sql = "\n".join(sql_lines).strip()
            blocks.append(current)
        sql_lines = []

    for line in sql_text.splitlines():
        marker = QUERY_MARKER.match(line)
        if marker:
            flush()
            current = QueryBlock(number=int(marker.group(1)), title=marker.group(2).strip())
            continue
        if current is None:
            continue
        stripped = line.strip()
        if stripped.startswith("--"):
            current.header.append(stripped.lstrip("-").strip())
        elif stripped:
            sql_lines.append(line)
    flush()
    return blocks


def run_business_queries(
    sql_file: Path,
    database_url: str,
    logger=None,
    row_limit: int = 15,
    output_file: Optional[Path] = None,
) -> list[QueryResult]:
    """Run every block and return the results (also written to *output_file*)."""
    import logging

    from .load import get_engine

    logger = logger or logging.getLogger(LOGGER_NAME)
    blocks = parse_queries(Path(sql_file).read_text(encoding="utf-8"))
    if not blocks:
        logger.warning("No queries found in %s", sql_file)
        return []

    engine = get_engine(database_url)
    results: list[QueryResult] = []
    lines: list[str] = ["BUSINESS QUERY RESULTS", "=" * 78, ""]

    for block in blocks:
        result = QueryResult(number=block.number, title=block.title)
        try:
            with engine.connect() as connection:
                cursor = connection.execute(text(block.sql))
                result.columns = list(cursor.keys())
                result.rows = [tuple(row) for row in cursor.fetchmany(row_limit)]
        except SQLAlchemyError as exc:
            result.error = str(exc).split("\n")[0]
            logger.error("Query %s failed: %s", block.number, result.error)
        results.append(result)

        lines.append(f"QUERY {result.number}: {result.title}")
        lines.append("-" * 78)
        if not result.ok:
            lines.append(f"  ERROR: {result.error}")
        elif not result.rows:
            lines.append("  (no rows - the loaded dataset does not cover this question yet)")
        else:
            lines.append("  " + " | ".join(result.columns))
            for row in result.rows:
                lines.append("  " + " | ".join("" if value is None else str(value) for value in row))
        lines.append("")

        if result.ok:
            logger.info("Query %s ran: %s rows returned", result.number, len(result.rows))

    if output_file is not None:
        output_file.parent.mkdir(parents=True, exist_ok=True)
        output_file.write_text("\n".join(lines), encoding="utf-8")
        logger.info("Business query output written to %s", output_file)

    return results


def format_results(results: Iterable[QueryResult]) -> str:
    """Plain-text rendering used by the pipeline summary."""
    lines: list[str] = []
    for result in results:
        lines.append(f"Query {result.number}: {result.title} -> {len(result.rows)} rows" if result.ok else f"Query {result.number}: FAILED ({result.error})")
    return "\n".join(lines)
