"""Tests for the extraction stage - no network access is used.

A fake ``requests.Session`` plays back scripted responses so the retry, rate
limit, budget, pagination and cache behaviour can be asserted deterministically.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import requests

from src.config import Settings
from src.extract import (
    APIAuthError,
    APIBudgetExceeded,
    APINotFound,
    CricketDatabaseClient,
    ExtractionError,
    _cache_path,
    _read_cache,
    _write_cache,
    extract_data,
    save_raw_payload,
)


class FakeResponse:
    def __init__(self, status_code: int = 200, payload=None, headers: dict | None = None, invalid_json: bool = False):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self._invalid_json = invalid_json

    def json(self):
        if self._invalid_json:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return self._payload


class FakeSession:
    """Returns the queued responses in order and records every call."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url, dict(params or {})))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def make_client(responses, **kwargs) -> tuple[CricketDatabaseClient, FakeSession, list[float]]:
    sleeps: list[float] = []
    session = FakeSession(responses)
    client = CricketDatabaseClient(
        api_key="cdb_live_test_key",
        session=session,
        sleeper=sleeps.append,
        requests_per_minute=0,  # disable throttling in tests
        **kwargs,
    )
    return client, session, sleeps


# --------------------------------------------------------------------------- #
# Happy path and pagination
# --------------------------------------------------------------------------- #
def test_single_page_matches():
    payload = {"data": [{"match": "m1"}, {"match": "m2"}], "meta": {"total_pages": 1, "next_page": None}}
    client, session, _ = make_client([FakeResponse(200, payload)])
    rows = client.fetch_matches({"format": ["t20i"], "limit": 50})
    assert [row["match"] for row in rows] == ["m1", "m2"]
    assert len(session.calls) == 1
    assert client.calls_made == 1


def test_pagination_follows_total_pages():
    page_one = {"data": [{"match": "m1"}], "meta": {"total_pages": 2, "next_page": "cursor-2"}}
    page_two = {"data": [{"match": "m2"}], "meta": {"total_pages": 2, "next_page": None}}
    client, session, _ = make_client([FakeResponse(200, page_one), FakeResponse(200, page_two)])
    rows = client.fetch_matches({"format": ["t20i"]})
    assert [row["match"] for row in rows] == ["m1", "m2"]
    assert session.calls[1][1]["page"] == 2


def test_each_format_is_requested_separately():
    response = {"data": [{"match": "m1"}], "meta": {"total_pages": 1, "next_page": None}}
    client, session, _ = make_client([FakeResponse(200, response), FakeResponse(200, response)])
    client.fetch_matches({"format": ["t20i", "odi"]})
    assert session.calls[0][1]["format"] == "t20i"
    assert session.calls[1][1]["format"] == "odi"


def test_duplicate_matches_across_formats_are_collapsed():
    response = {"data": [{"match": "m1"}], "meta": {"total_pages": 1, "next_page": None}}
    client, _, _ = make_client([FakeResponse(200, response), FakeResponse(200, response)])
    rows = client.fetch_matches({"format": ["t20i", "odi"]})
    assert len(rows) == 1


# --------------------------------------------------------------------------- #
# Error handling and retries
# --------------------------------------------------------------------------- #
def test_server_error_is_retried_then_succeeds():
    ok = {"data": {"match": "m1"}, "meta": {}}
    client, session, sleeps = make_client([FakeResponse(500), FakeResponse(200, ok)])
    payload = client.fetch_match("m1")
    assert payload["data"]["match"] == "m1"
    assert len(session.calls) == 2
    assert sleeps  # backoff was applied


def test_timeout_is_retried():
    ok = {"data": {"match": "m1"}, "meta": {}}
    client, session, _ = make_client([requests.Timeout("timed out"), FakeResponse(200, ok)])
    assert client.fetch_match("m1")["data"]["match"] == "m1"
    assert len(session.calls) == 2


def test_rate_limit_honours_retry_after():
    ok = {"data": {"match": "m1"}, "meta": {}}
    client, session, sleeps = make_client([FakeResponse(429, headers={"Retry-After": "7"}), FakeResponse(200, ok)])
    client.fetch_match("m1")
    assert 7.0 in sleeps


def test_auth_error_is_not_retried():
    client, session, _ = make_client([FakeResponse(401, {"error": {"code": "unauthorized", "message": "bad key"}})])
    with pytest.raises(APIAuthError):
        client.fetch_match("m1")
    assert len(session.calls) == 1


def test_not_found_raises_without_retry():
    client, session, _ = make_client([FakeResponse(404, {"error": {"code": "not_found", "message": "no match"}})])
    with pytest.raises(APINotFound):
        client.fetch_scorecard("missing")
    assert len(session.calls) == 1


def test_exhausted_retries_raise_extraction_error():
    client, session, _ = make_client([FakeResponse(500) for _ in range(3)], max_retries=3)
    with pytest.raises(ExtractionError):
        client.fetch_match("m1")
    assert len(session.calls) == 3


def test_malformed_json_is_retried_then_raises():
    client, _, _ = make_client([FakeResponse(200, invalid_json=True)], max_retries=1)
    with pytest.raises(ExtractionError):
        client.fetch_match("m1")


def test_api_error_envelope_is_raised():
    client, _, _ = make_client(
        [FakeResponse(403, {"error": {"code": "upgrade_required", "message": "needs a paid plan"}})]
    )
    with pytest.raises(APIAuthError):
        client.fetch_match("m1")


def test_call_budget_is_enforced():
    ok = {"data": {"match": "m1"}, "meta": {}}
    client, session, _ = make_client([FakeResponse(200, ok)], max_calls=1)
    client.fetch_match("m1")
    with pytest.raises(APIBudgetExceeded):
        client.fetch_match("m2")
    assert len(session.calls) == 1


def test_client_requires_a_key():
    with pytest.raises(APIAuthError):
        CricketDatabaseClient(api_key="", session=FakeSession([]))


# --------------------------------------------------------------------------- #
# Cache
# --------------------------------------------------------------------------- #
def test_cache_round_trip(tmp_path: Path):
    path = _cache_path(tmp_path, "2026-09-17-sri-lanka-v-england", "scorecard")
    assert path.name.endswith("__scorecard.json")
    _write_cache(path, {"data": {"match": "x"}})
    assert _read_cache(path) == {"data": {"match": "x"}}
    assert _read_cache(tmp_path / "missing.json") is None


def test_corrupt_cache_file_is_ignored(tmp_path: Path):
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")
    assert _read_cache(path) is None


# --------------------------------------------------------------------------- #
# Sample source and raw preservation
# --------------------------------------------------------------------------- #
def test_sample_source_replays_the_fixture(tmp_path: Path, sample_payload):
    fixture = tmp_path / "sample.json"
    fixture.write_text(json.dumps(sample_payload), encoding="utf-8")
    settings = Settings(data_source="sample", sample_file=fixture)
    result = extract_data(settings)
    assert result.source == "sample"
    assert result.calls_made == 0
    assert result.payload["provenance"]["synthetic"] is True
    assert result.match_count > 0


def test_sample_source_raises_when_fixture_missing(tmp_path: Path):
    settings = Settings(data_source="sample", sample_file=tmp_path / "nope.json")
    with pytest.raises(ExtractionError):
        extract_data(settings)


def test_raw_payload_is_saved_untouched(tmp_path: Path, sample_payload):
    fixture = tmp_path / "sample.json"
    fixture.write_text(json.dumps(sample_payload), encoding="utf-8")
    settings = Settings(data_source="sample", sample_file=fixture, raw_dir=tmp_path / "raw")
    result = extract_data(settings)
    path = save_raw_payload(result, settings)
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert len(stored["matches"]) == len(sample_payload["matches"])
    assert stored["scorecards"].keys() == sample_payload["scorecards"].keys()


def test_settings_describe_masks_secrets():
    settings = Settings(
        api_key="cdb_live_supersecretvalue",
        database_url_override="postgresql+psycopg2://user:pw@localhost:5432/db",
    )
    description = settings.describe()
    assert "supersecret" not in description["api_key"]
    assert "pw@" not in description["database_url"]
    assert "***" in description["database_url"]
