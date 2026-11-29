"""Pipeline orchestration - one command runs the whole ETL.

    python -m src.pipeline                 # extract -> transform -> validate -> load -> charts
    python -m src.pipeline --source sample # offline demo with the bundled fixture
    python -m src.pipeline --skip-load     # everything except PostgreSQL
    python -m src.pipeline --run-queries   # also execute sql/business_queries.sql
    python -m src.pipeline --dry-run       # extract/transform/validate, no database writes

Stage contract
--------------
Each stage returns a :class:`StageResult`.  A failing stage is recorded as
``failed``, the pipeline keeps going only with the stages that do not depend on
it, and the process exits with code 1 - it never reports success after a
failure, and it never swallows an exception silently.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

import pandas as pd

from . import __version__
from .analytics import run_business_queries
from .config import Settings, get_settings
from .extract import ExtractionError, ExtractionResult, extract_data, save_raw_payload
from .db_setup import check_connection
from .load import LoadError, LoadStats, load_all
from .logging_config import setup_logging
from .transform import TransformResult, save_processed, transform_raw
from .validate import ValidationReport, validate_dataset
from .visualize import create_all

LOGGER_NAME = "cricket_etl.pipeline"


# --------------------------------------------------------------------------- #
# Stage bookkeeping
# --------------------------------------------------------------------------- #
@dataclass
class StageResult:
    name: str
    status: str = "pending"          # success | failed | skipped
    seconds: float = 0.0
    detail: dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.status in {"success", "skipped"}


class Pipeline:
    """Runs the ETL stages in order and records what happened."""

    def __init__(self, settings: Settings, logger, run_id: str) -> None:
        self.settings = settings
        self.logger = logger
        self.run_id = run_id
        self.stages: list[StageResult] = []
        self.raw_result: Optional[ExtractionResult] = None
        self.transform_result: Optional[TransformResult] = None
        self.validation: Optional[ValidationReport] = None
        self.frames: dict[str, pd.DataFrame] = {}
        self.load_stats: Optional[LoadStats] = None
        self.visuals: dict[str, Optional[Path]] = {}
        self.analytics_ok: Optional[bool] = None

    # -- helpers ------------------------------------------------------------ #
    def _run_stage(self, name: str, func: Callable[[], dict[str, Any]]) -> StageResult:
        started = time.time()
        self.logger.info("---- stage: %s ----", name)
        try:
            detail = func() or {}
        except Exception as exc:  # noqa: BLE001 - every stage failure is recorded
            elapsed = time.time() - started
            self.logger.error("Stage %s FAILED after %.2fs: %s", name, elapsed, exc)
            self.logger.debug("Traceback:\n%s", traceback.format_exc())
            result = StageResult(name=name, status="failed", seconds=elapsed, error=str(exc))
        else:
            elapsed = time.time() - started
            result = StageResult(name=name, status="success", seconds=elapsed, detail=detail)
            self.logger.info("Stage %s finished in %.2fs", name, elapsed)
        self.stages.append(result)
        return result

    def _skip(self, name: str, reason: str) -> None:
        self.logger.info("---- stage: %s skipped (%s) ----", name, reason)
        self.stages.append(StageResult(name=name, status="skipped", detail={"reason": reason}))

    # -- stages ------------------------------------------------------------- #
    def stage_extract(self) -> dict[str, Any]:
        self.raw_result = extract_data(self.settings, self.logger)
        return self.raw_result.summary()

    def stage_save_raw(self) -> dict[str, Any]:
        if self.raw_result is None:
            raise ExtractionError("No extraction result to save")
        path = save_raw_payload(self.raw_result, self.settings, self.logger)
        return {"path": str(path), "bytes": path.stat().st_size}

    def stage_transform(self) -> dict[str, Any]:
        if self.raw_result is None:
            raise ExtractionError("No raw payload available for transformation")
        self.transform_result = transform_raw(self.raw_result.payload, self.logger)
        self.frames = dict(self.transform_result.frames)
        return {"rows": self.transform_result.stats.clean_counts}

    def stage_validate(self) -> dict[str, Any]:
        if self.transform_result is None:
            raise ExtractionError("Nothing to validate - the transform stage produced no data")
        self.frames, self.validation = validate_dataset(
            self.frames, self.transform_result.stats, source=self.settings.data_source
        )
        json_path = self.settings.processed_dir / "quality_report.json"
        text_path = self.settings.logs_dir / "quality_report.txt"
        self.validation.save(json_path, text_path, self.logger)
        return {"summary": self.validation.summary(), "report": str(json_path)}

    def stage_save_processed(self) -> dict[str, Any]:
        written = save_processed(self.frames, self.settings, self.logger)
        return {"files": written}

    def stage_load(self) -> dict[str, Any]:
        status = check_connection(self.settings)
        if not status.ok:
            raise LoadError(
                f"{status.message} {status.hint} "
                "(run 'python scripts/setup_database.py' to create/repair the connection, "
                "or use --skip-load)"
            )
        self.logger.info("Database connection OK: %s", status.message)
        self.load_stats = load_all(
            frames=self.frames,
            database_url=self.settings.database_url,
            schema_file=self.settings.schema_file,
            run_id=self.run_id,
            source=self.settings.data_source,
            logger=self.logger,
        )
        return self.load_stats.summary()

    def stage_queries(self) -> dict[str, Any]:
        results = run_business_queries(
            sql_file=self.settings.business_queries_file,
            database_url=self.settings.database_url,
            logger=self.logger,
            output_file=self.settings.logs_dir / "business_query_results.txt",
        )
        self.analytics_ok = all(result.ok for result in results)
        return {
            "queries": len(results),
            "failed": [r.number for r in results if not r.ok],
            "rows": {r.number: len(r.rows) for r in results},
        }

    def stage_visualize(self) -> dict[str, Any]:
        self.visuals = create_all(self.frames, self.settings.viz_dir, self.logger)
        return {name: (str(path) if path else None) for name, path in self.visuals.items()}

    # -- orchestration ------------------------------------------------------ #
    def run(self) -> int:
        options = self.settings.extras
        started = time.time()

        self.logger.info("=" * 70)
        self.logger.info("Cricket Analytics ETL pipeline v%s - run %s", __version__, self.run_id)
        self.logger.info("=" * 70)
        for key, value in self.settings.describe().items():
            self.logger.info("config  %-20s : %s", key, value)

        # 1-3. extract and preserve the raw payload --------------------------- #
        if options.get("skip_extract"):
            self._load_existing_raw()
            self._skip("extract", "reusing data/raw/raw_cricket_data.json")
        else:
            result = self._run_stage("extract", self.stage_extract)
            if result.status == "failed":
                return self._finish(started, fatal="extraction failed")
            self._run_stage("save_raw", self.stage_save_raw)

        # 4-6. transform, validate, persist ---------------------------------- #
        if self._run_stage("transform", self.stage_transform).status == "failed":
            return self._finish(started, fatal="transformation failed")

        validate_result = self._run_stage("validate", self.stage_validate)
        if validate_result.status == "failed":
            return self._finish(started, fatal="validation failed")

        self._run_stage("save_processed", self.stage_save_processed)

        # 7-9. load ---------------------------------------------------------- #
        if options.get("skip_load"):
            self._skip("load", "--skip-load")
        elif options.get("dry_run_load"):
            self._run_stage("load_dry_run", self._dry_run_load)
            self._skip("load", "dry-run requested")
        else:
            load_result = self._run_stage("load", self.stage_load)
            if load_result.status == "failed":
                self.logger.error("Load failed: %s", load_result.error)
                self.logger.error("The warehouse was NOT updated. Clean CSVs are still available in data/processed/.")

        # 10. business queries ------------------------------------------------ #
        if options.get("run_queries"):
            if self.load_stats is None:
                self._skip("queries", "no successful load in this run")
            else:
                self._run_stage("queries", self.stage_queries)
        else:
            self._skip("queries", "pass --run-queries to execute sql/business_queries.sql")

        # 11. visualisations -------------------------------------------------- #
        if options.get("no_viz"):
            self._skip("visualize", "--no-viz")
        else:
            self._run_stage("visualize", self.stage_visualize)

        # 12. summary --------------------------------------------------------- #
        return self._finish(started)

    # -- internal helpers --------------------------------------------------- #
    def _load_existing_raw(self) -> None:
        path = self.settings.raw_file
        if not path.exists():
            raise ExtractionError(f"--skip-extract needs an existing raw payload at {path}")
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        self.raw_result = ExtractionResult(payload=payload, source=str(payload.get("provenance", {}).get("provider", "raw file")))
        self.logger.info("Reusing raw payload %s (%s matches)", path, len(payload.get("matches", [])))

    def _dry_run_load(self) -> dict[str, Any]:
        stats = load_all(
            frames=self.frames,
            database_url=self.settings.database_url,
            schema_file=self.settings.schema_file,
            run_id=self.run_id,
            source=self.settings.data_source,
            logger=self.logger,
            dry_run=True,
        )
        return stats.summary()

    def _finish(self, started: float, fatal: Optional[str] = None) -> int:
        total = time.time() - started
        failed = [stage.name for stage in self.stages if stage.status == "failed"]
        status = "FAILED" if (failed or fatal) else "SUCCESS"

        self.logger.info("=" * 70)
        self.logger.info("PIPELINE %s in %.2fs", status, total)
        for stage in self.stages:
            self.logger.info(
                "  %-14s %-8s %6.2fs %s",
                stage.name,
                stage.status.upper(),
                stage.seconds,
                stage.error or "",
            )
        self.logger.info("=" * 70)

        summary = {
            "run_id": self.run_id,
            "version": __version__,
            "status": status,
            "fatal": fatal,
            "source": self.settings.data_source,
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "total_seconds": round(total, 2),
            "stages": [asdict(stage) for stage in self.stages],
            "extraction": self.raw_result.summary() if self.raw_result else None,
            "validation": self.validation.summary() if self.validation else None,
            "load": self.load_stats.summary() if self.load_stats else None,
            "visualizations": {name: (str(path) if path else None) for name, path in self.visuals.items()},
            "processed_dir": str(self.settings.processed_dir),
            "quality_report": str(self.settings.processed_dir / "quality_report.json"),
        }
        summary_path = self.settings.logs_dir / f"pipeline_summary_{self.run_id}.json"
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
        self.logger.info("Summary written to %s", summary_path)

        self._print_summary(summary)
        return 0 if status == "SUCCESS" else 1

    def _print_summary(self, summary: dict[str, Any]) -> None:
        """Human-readable console report (also captured in the log file)."""
        print()
        print("=" * 70)
        print(f" PIPELINE {summary['status']}  (run {summary['run_id']}, {summary['total_seconds']}s)")
        print("=" * 70)
        for stage in summary["stages"]:
            print(f"  {stage['name']:<14} {stage['status'].upper():<8} {stage['seconds']:>6.2f}s  {stage['error'] or ''}")
        extraction = summary.get("extraction")
        if extraction:
            print(f"\n  Extracted : {extraction['matches_listed']} matches, "
                  f"{extraction['scorecards']} scorecards, {extraction['api_calls']} API calls")
        validation = summary.get("validation")
        if validation:
            print(f"  Quality   : {validation['total_records']} records, "
                  f"{validation['invalid_records']} invalid, {validation['suspicious_records']} suspicious, "
                  f"{validation['duplicates_removed']} duplicates removed")
        load = summary.get("load")
        if load:
            print(f"  Loaded    : {load['total_rows']} rows into PostgreSQL")
        viz = [name for name, path in (summary.get("visualizations") or {}).items() if path]
        if viz:
            print(f"  Charts    : {', '.join(viz)}")
        print(f"  Quality report : {summary['quality_report']}")
        print("=" * 70)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.pipeline",
        description="Cricket Match & Player Performance Analytics ETL pipeline.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  python -m src.pipeline --source sample          offline demo, no API key\n"
            "  python -m src.pipeline                          live API -> PostgreSQL -> charts\n"
            "  python -m src.pipeline --skip-load --no-viz     extract/transform/validate only\n"
            "  python -m src.pipeline --run-queries            also run the SQL business queries\n"
        ),
    )
    parser.add_argument("--source", choices=["api", "sample"], help="data source (default: DATA_SOURCE from .env)")
    parser.add_argument("--limit", type=int, help="maximum number of matches to extract")
    parser.add_argument("--format", dest="formats", help="comma separated formats, e.g. t20i,odi")
    parser.add_argument("--from-date", help="extraction start date YYYY-MM-DD")
    parser.add_argument("--to-date", help="extraction end date YYYY-MM-DD")
    parser.add_argument("--competition", help="competition address filter, e.g. indian-premier-league")
    parser.add_argument("--skip-extract", action="store_true", help="reuse data/raw/raw_cricket_data.json")
    parser.add_argument("--refresh-cache", action="store_true", help="ignore data/raw/api_cache/ and call the API again")
    parser.add_argument("--skip-load", action="store_true", help="do not touch PostgreSQL")
    parser.add_argument("--dry-run", action="store_true", help="report what would be loaded, write nothing")
    parser.add_argument("--run-queries", action="store_true", help="run sql/business_queries.sql after the load")
    parser.add_argument("--no-viz", action="store_true", help="skip the Matplotlib charts")
    parser.add_argument("--log-level", default=None, help="DEBUG | INFO | WARNING | ERROR")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)

    overrides: dict[str, Any] = {}
    if args.source:
        overrides["data_source"] = args.source
    if args.limit:
        overrides["max_matches"] = args.limit
    if args.formats:
        overrides["formats"] = tuple(part.strip().lower() for part in args.formats.split(",") if part.strip())
    if args.from_date:
        overrides["date_from"] = args.from_date
    if args.to_date:
        overrides["date_to"] = args.to_date
    if args.competition:
        overrides["competition"] = args.competition
    if args.refresh_cache:
        overrides["use_cache"] = False
    if args.log_level:
        overrides["log_level"] = args.log_level.upper()

    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")

    try:
        settings = get_settings(**overrides)
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    settings.ensure_directories()
    logger, log_file = setup_logging(settings.logs_dir, settings.log_level)
    logger.info("Log file: %s", log_file)

    # The stage flags travel with the settings object (they are behaviour, not config).
    settings = Settings(**{**settings.__dict__, "extras": {
        "skip_extract": args.skip_extract,
        "skip_load": args.skip_load,
        "run_queries": args.run_queries,
        "no_viz": args.no_viz,
        "dry_run_load": args.dry_run,
    }})

    pipeline = Pipeline(settings=settings, logger=logger, run_id=run_id)
    return pipeline.run()


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    sys.exit(main())
