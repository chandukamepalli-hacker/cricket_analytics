"""Extraction stage - talk to the Cricket Database API and preserve the raw data.

Data source
-----------
`Cricket Database API <https://cricketdatabase.com/documentation>`_ (base address
``https://api.cricketdatabase.com/v1``), a documented JSON REST API:

* ``GET /matches``                       - list matches (date / format / competition filters)
* ``GET /matches/{match}``               - one match: teams, toss, venue, result, innings totals
* ``GET /matches/{match}/scorecard``     - batting, bowling, extras, fall of wickets

Authentication is a bearer key (``Authorization: Bearer cdb_live_...``).  The key
is read from ``.env`` only.  Free plan: 50 calls/day, 10 calls/minute, the last
30 days in full.

Design notes
------------
* Every response body is stored **verbatim** in ``data/raw/raw_cricket_data.json``
  before any transformation, so the pipeline is always reproducible and the
  original payload can be audited.
* Per-endpoint responses are also cached in ``data/raw/api_cache/``.  A rerun
  therefore costs 1 call instead of 2 per match - important on a 50-call plan.
* A hard call budget (``MAX_API_CALLS``) stops the run before the daily quota is
  exhausted; the pipeline then reports exactly how many matches it managed.
* ``DATA_SOURCE=sample`` replays a bundled fixture through the *same* code path,
  so the pipeline, the SQL and the tests can be demonstrated with no key at all.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

import requests

from .config import Settings

LOGGER_NAME = "cricket_etl.extract"


# --------------------------------------------------------------------------- #
# Exceptions
# --------------------------------------------------------------------------- #
class ExtractionError(RuntimeError):
    """Base class for every extraction failure."""


class APIClientError(ExtractionError):
    """The API answered with an error status or an unusable body."""

    def __init__(self, message: str, status_code: int | None = None, code: str | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class APIAuthError(APIClientError):
    """401/403 - the key is missing, revoked or the plan does not cover the call."""


class APINotFound(APIClientError):
    """404 - the match or endpoint does not exist (often: no ball-by-ball data)."""


class APIRateLimitError(APIClientError):
    """429 - rate limit or daily quota hit."""


class APIBudgetExceeded(ExtractionError):
    """The locally configured ``MAX_API_CALLS`` budget is spent."""


# --------------------------------------------------------------------------- #
# Result containers
# --------------------------------------------------------------------------- #
@dataclass
class ExtractionResult:
    """Everything the transform stage needs, plus extraction statistics."""

    payload: dict[str, Any]
    source: str
    calls_made: int = 0
    cache_hits: int = 0
    failures: list[dict[str, str]] = field(default_factory=list)

    @property
    def match_count(self) -> int:
        return len(self.payload.get("matches", []))

    @property
    def detail_count(self) -> int:
        return len(self.payload.get("match_details", {}))

    @property
    def scorecard_count(self) -> int:
        return len(self.payload.get("scorecards", {}))

    def summary(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "matches_listed": self.match_count,
            "match_details": self.detail_count,
            "scorecards": self.scorecard_count,
            "api_calls": self.calls_made,
            "cache_hits": self.cache_hits,
            "failures": len(self.failures),
        }


# --------------------------------------------------------------------------- #
# HTTP client
# --------------------------------------------------------------------------- #
class CricketDatabaseClient:
    """Thin, defensive wrapper around the Cricket Database REST API."""

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.cricketdatabase.com/v1",
        timeout: int = 30,
        max_retries: int = 4,
        backoff_seconds: float = 2.0,
        requests_per_minute: int = 10,
        max_calls: int = 40,
        session: Optional[requests.Session] = None,
        logger=None,
        sleeper=time.sleep,
    ) -> None:
        if not api_key:
            raise APIAuthError("No API key supplied to the client.")
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max(1, max_retries)
        self.backoff_seconds = backoff_seconds
        self.requests_per_minute = requests_per_minute
        self.max_calls = max_calls
        self.session = session or requests.Session()
        self.logger = logger
        self._sleep = sleeper
        self.calls_made = 0
        self._last_call_ts = 0.0

    # -- internals ---------------------------------------------------------- #
    @property
    def _min_interval(self) -> float:
        return 60.0 / self.requests_per_minute if self.requests_per_minute else 0.0

    def _log(self, level: str, message: str, *args: object) -> None:
        if self.logger is not None:
            getattr(self.logger, level)(message, *args)

    def _throttle(self) -> None:
        """Stay under the documented calls-per-minute limit."""
        if self._min_interval <= 0:
            return
        elapsed = time.monotonic() - self._last_call_ts
        remaining = self._min_interval - elapsed
        if remaining > 0:
            self._sleep(remaining)

    def _request(self, path: str, params: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
        """GET ``path`` and return the parsed JSON envelope.

        Retries timeouts, connection errors, 5xx and 429 responses with
        exponential backoff.  Never retries 401/403 (the key is the problem) and
        never retries 404 (the resource simply is not there).
        """
        if self.calls_made >= self.max_calls:
            raise APIBudgetExceeded(
                f"Local API call budget of {self.max_calls} reached - rerun tomorrow "
                f"(the cached matches are reused) or raise MAX_API_CALLS."
            )

        url = f"{self.base_url}{path}"
        headers = {"Authorization": f"Bearer {self.api_key}", "Accept": "application/json"}
        last_error: Exception | None = None

        for attempt in range(1, self.max_retries + 1):
            self._throttle()
            try:
                response = self.session.get(url, params=dict(params or {}), headers=headers, timeout=self.timeout)
            except (requests.Timeout, requests.ConnectionError) as exc:
                last_error = exc
                self._log("warning", "Network error on %s (attempt %s/%s): %s", path, attempt, self.max_retries, exc)
            else:
                self.calls_made += 1
                self._last_call_ts = time.monotonic()
                status = response.status_code

                if status == 200:
                    try:
                        payload = response.json()
                    except ValueError as exc:  # malformed JSON
                        last_error = APIClientError(f"Malformed JSON from {path}: {exc}", status)
                        self._log("warning", "Malformed JSON on %s (attempt %s)", path, attempt)
                    else:
                        if not isinstance(payload, dict):
                            raise APIClientError(f"Unexpected JSON shape from {path}: {type(payload).__name__}", status)
                        if "error" in payload and payload.get("error"):
                            error = payload["error"] or {}
                            raise APIClientError(
                                f"API error on {path}: {error.get('code')} - {error.get('message')}",
                                status,
                                error.get("code"),
                            )
                        return payload

                elif status in (401, 403):
                    code = self._error_code(response)
                    raise APIAuthError(
                        f"Authorisation failed on {path} (HTTP {status}, code={code}). "
                        "Check CRICKET_API_KEY and your plan coverage.",
                        status,
                        code,
                    )
                elif status == 404:
                    raise APINotFound(f"Not found: {path} (code={self._error_code(response)})", status)
                elif status == 429:
                    wait = self._retry_after_seconds(response)
                    last_error = APIRateLimitError(f"Rate limited on {path}", status)
                    self._log("warning", "Rate limited on %s - sleeping %.1fs", path, wait)
                    self._sleep(wait)
                    continue
                elif 500 <= status < 600:
                    last_error = APIClientError(f"Server error {status} on {path}", status)
                    self._log("warning", "HTTP %s on %s (attempt %s/%s)", status, path, attempt, self.max_retries)
                else:
                    code = self._error_code(response)
                    raise APIClientError(f"HTTP {status} on {path} (code={code})", status, code)

            # Exponential backoff before the next attempt.
            if attempt < self.max_retries:
                self._sleep(self.backoff_seconds * (2 ** (attempt - 1)))

        raise ExtractionError(f"Giving up on {path} after {self.max_retries} attempts: {last_error}")

    @staticmethod
    def _error_code(response: requests.Response) -> str:
        try:
            body = response.json()
        except ValueError:
            return "unknown"
        if isinstance(body, dict):
            error = body.get("error")
            if isinstance(error, dict):
                return str(error.get("code", "unknown"))
        return "unknown"

    @staticmethod
    def _retry_after_seconds(response: requests.Response) -> float:
        header = response.headers.get("Retry-After")
        if header:
            try:
                return max(1.0, float(header))
            except ValueError:
                pass
        return 10.0

    # -- public API --------------------------------------------------------- #
    def fetch_matches(self, params: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Return match list rows, looping over formats and pages.

        The ``/matches`` endpoint accepts a single ``format`` per call, so the
        configured format tuple is expanded into one paginated request series
        each.  Pagination follows ``meta.total_pages`` / ``meta.next_page``.
        """
        formats = params.get("format")
        format_list: Iterable[Optional[str]]
        if isinstance(formats, (list, tuple, set)):
            format_list = list(formats) or [None]
        else:
            format_list = [formats]

        base_params = {k: v for k, v in params.items() if k != "format"}
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()

        for fmt in format_list:
            page = 1
            while True:
                query = dict(base_params)
                query["page"] = page
                if fmt:
                    query["format"] = fmt

                self._log("info", "GET /matches format=%s page=%s", fmt or "<all>", page)
                payload = self._request("/matches", query)
                data = payload.get("data") or []
                meta = payload.get("meta") or {}

                for row in data:
                    key = row.get("match")
                    if key and key not in seen:
                        seen.add(key)
                        rows.append(row)

                total_pages = int(meta.get("total_pages") or 1)
                if not data or page >= total_pages or not meta.get("next_page"):
                    break
                if len(rows) >= self.max_calls:  # cheap safety net
                    break
                page += 1

            if len(rows) >= 10_000:  # pragma: no cover - defensive
                break

        self._log("info", "Listed %s unique matches", len(rows))
        return rows

    def fetch_match(self, match_key: str) -> dict[str, Any]:
        """``GET /matches/{match}`` - one match with toss, venue and result."""
        return self._request(f"/matches/{match_key}")

    def fetch_scorecard(self, match_key: str) -> dict[str, Any]:
        """``GET /matches/{match}/scorecard`` - batting and bowling lines."""
        return self._request(f"/matches/{match_key}/scorecard")


# --------------------------------------------------------------------------- #
# Cache helpers
# --------------------------------------------------------------------------- #
def _safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("_") or "item"


def _cache_path(cache_dir: Path, match_key: str, kind: str) -> Path:
    return cache_dir / f"{_safe_name(match_key)}__{kind}.json"


def _read_cache(path: Path) -> Optional[dict[str, Any]]:
    if not path.exists():
        return None
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def _write_cache(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    tmp.replace(path)


# --------------------------------------------------------------------------- #
# Stage entry point
# --------------------------------------------------------------------------- #
def extract_data(settings: Settings, logger=None) -> ExtractionResult:
    """Run the extraction stage and return the preserved raw payload."""
    if logger is None:
        import logging

        logger = logging.getLogger(LOGGER_NAME)

    if settings.data_source == "sample":
        return _extract_from_sample(settings, logger)
    return _extract_from_api(settings, logger)


def _base_provenance(settings: Settings, source: str) -> dict[str, Any]:
    start, end = settings.resolved_date_range
    return {
        "provider": "Cricket Database API" if source == "api" else "bundled sample fixture",
        "base_url": settings.base_url,
        "extracted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "filters": {
            "formats": list(settings.formats),
            "competition": settings.competition,
            "date_from": start,
            "date_to": end,
            "coverage": settings.coverage,
            "max_matches": settings.max_matches,
        },
        "synthetic": source == "sample",
    }


def _extract_from_api(settings: Settings, logger) -> ExtractionResult:
    """Call the live API: 1 list call, then detail + scorecard per match."""
    settings.ensure_directories()
    client = CricketDatabaseClient(
        api_key=settings.api_key or "",
        base_url=settings.base_url,
        timeout=settings.request_timeout,
        max_retries=settings.max_retries,
        backoff_seconds=settings.retry_backoff_seconds,
        requests_per_minute=settings.requests_per_minute,
        max_calls=settings.max_api_calls,
        logger=logger,
    )

    logger.info("Extraction started from %s", settings.base_url)
    logger.info("Scope: %s", settings.describe()["date_window"])

    matches = client.fetch_matches(settings.api_query_params())
    if len(matches) > settings.max_matches:
        logger.info("Trimming %s matches to MAX_MATCHES=%s", len(matches), settings.max_matches)
        matches = matches[: settings.max_matches]
    if not matches:
        logger.warning("The API returned no matches for this scope.")
    else:
        logger.info("Extracted %s match rows (%s API calls so far)", len(matches), client.calls_made)

    details: dict[str, Any] = {}
    scorecards: dict[str, Any] = {}
    failures: list[dict[str, str]] = []
    cache_hits = 0

    for row in matches:
        key = row.get("match")
        if not key:
            failures.append({"match": "<unknown>", "stage": "list", "error": "row without match address"})
            continue
        for kind, fetcher, target in (
            ("detail", client.fetch_match, details),
            ("scorecard", client.fetch_scorecard, scorecards),
        ):
            path = _cache_path(settings.cache_dir, key, kind)
            if settings.use_cache:
                cached = _read_cache(path)
                if cached is not None:
                    target[key] = cached
                    cache_hits += 1
                    continue
            try:
                payload = fetcher(key)
            except APIBudgetExceeded as exc:
                logger.warning("Stopping extraction: %s", exc)
                failures.append({"match": key, "stage": kind, "error": str(exc)})
                break
            except APINotFound as exc:
                logger.warning("No %s for %s (%s) - continuing", kind, key, exc)
                failures.append({"match": key, "stage": kind, "error": str(exc)})
                continue
            except ExtractionError as exc:
                logger.error("Failed to fetch %s for %s: %s", kind, key, exc)
                failures.append({"match": key, "stage": kind, "error": str(exc)})
                continue
            target[key] = payload
            if settings.use_cache:
                _write_cache(path, payload)

    payload: dict[str, Any] = {
        "provenance": {
            **_base_provenance(settings, "api"),
            "endpoints": ["GET /matches", "GET /matches/{match}", "GET /matches/{match}/scorecard"],
            "api_calls": client.calls_made,
            "cache_hits": cache_hits,
            "plan_note": "Free plan: 50 calls/day, 10 calls/minute, last 30 days in full.",
        },
        "matches": matches,
        "match_details": details,
        "scorecards": scorecards,
        "failures": failures,
    }

    logger.info(
        "Extraction finished: %s matches, %s details, %s scorecards, %s API calls, %s cache hits, %s failures",
        len(matches), len(details), len(scorecards), client.calls_made, cache_hits, len(failures),
    )
    return ExtractionResult(
        payload=payload,
        source="api",
        calls_made=client.calls_made,
        cache_hits=cache_hits,
        failures=failures,
    )


def _extract_from_sample(settings: Settings, logger) -> ExtractionResult:
    """Replay the bundled fixture - identical payload shape, zero API calls."""
    path = settings.sample_file
    if not path.exists():
        raise ExtractionError(
            f"Sample fixture not found at {path}. Regenerate it with "
            f"'python scripts/generate_sample_data.py' or run with DATA_SOURCE=api."
        )
    logger.info("Extraction started from bundled sample fixture: %s", path)
    with path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)

    if "matches" not in payload:
        raise ExtractionError(f"{path} is not a valid raw payload: no 'matches' key")

    payload.setdefault("provenance", {})
    payload["provenance"].update(
        {
            "provider": "bundled sample fixture (synthetic)",
            "synthetic": True,
            "replayed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "note": "Synthetic fixture for offline demo and tests. No number in it is a real cricket result.",
        }
    )
    logger.info(
        "Loaded %s matches, %s details, %s scorecards from the fixture",
        len(payload.get("matches", [])),
        len(payload.get("match_details", {})),
        len(payload.get("scorecards", {})),
    )
    return ExtractionResult(payload=payload, source="sample", calls_made=0, cache_hits=0, failures=[])


def save_raw_payload(result: ExtractionResult, settings: Settings, logger=None) -> Path:
    """Persist the untouched raw payload before any transformation."""
    settings.raw_dir.mkdir(parents=True, exist_ok=True)
    path = settings.raw_file
    tmp = path.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(result.payload, handle, ensure_ascii=False, indent=2)
    tmp.replace(path)
    size_kb = path.stat().st_size / 1024
    if logger is not None:
        logger.info("Raw payload preserved at %s (%.1f KB)", path, size_kb)
    return path
