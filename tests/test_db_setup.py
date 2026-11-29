"""Tests for the pgAdmin connection helpers (no real server is contacted)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.config import Settings
from src.db_setup import (
    check_connection,
    connection_lines,
    diagnose_error,
    ensure_database,
    ensure_env_file,
    mask_secret,
    pgadmin_server_config,
    upsert_env_file,
    write_pgadmin_config,
)


# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #
class FakePgError(Exception):
    """Stands in for psycopg2.OperationalError, with an optional pgcode."""

    def __init__(self, message: str, pgcode: str | None = None):
        super().__init__(message)
        self.pgcode = pgcode


class FakeCursor:
    def __init__(self, version: str = "PostgreSQL 16.2 on x86_64-pc-linux-gnu"):
        self._version = version
        self.executed: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, statement):
        self.executed.append(str(statement))

    def fetchone(self):
        return (self._version,)


class FakeConnection:
    def __init__(self, version: str = "PostgreSQL 16.2 on x86_64-pc-linux-gnu"):
        self.autocommit = False
        self._cursor = FakeCursor(version)
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self):
        return self._cursor

    def close(self):
        self.closed = True


def _settings(**overrides) -> Settings:
    base = dict(db_host="localhost", db_port=5432, db_name="cricket_analytics",
                db_user="postgres", db_password="secret")
    base.update(overrides)
    return Settings(**base)


# --------------------------------------------------------------------------- #
# Connection check
# --------------------------------------------------------------------------- #
def test_check_connection_success():
    status = check_connection(_settings(), connect=lambda config: FakeConnection())
    assert status.ok is True
    assert "PostgreSQL 16.2" in status.server_version
    assert "cricket_analytics" in status.message


def test_check_connection_reports_missing_database_but_reachable_server():
    calls = {"n": 0}

    def fake_connect(config):
        calls["n"] += 1
        if config["dbname"] == "cricket_analytics":
            raise FakePgError('FATAL:  database "cricket_analytics" does not exist', "3D000")
        return FakeConnection()

    status = check_connection(_settings(), connect=fake_connect)
    assert status.ok is False
    assert status.database_exists is False
    assert "does not exist" in status.message
    assert "setup_database.py" in status.hint


def test_check_connection_reports_wrong_password():
    def fake_connect(config):
        raise FakePgError('FATAL:  password authentication failed for user "postgres"', "28P01")

    status = check_connection(_settings(), connect=fake_connect)
    assert status.ok is False
    assert "Password authentication failed" in status.message
    assert "DB_PASSWORD" in status.hint


def test_check_connection_reports_server_down():
    def fake_connect(config):
        raise FakePgError("could not connect to server: Connection refused")

    status = check_connection(_settings(db_port=5433), connect=fake_connect)
    assert status.ok is False
    assert "No PostgreSQL server answered at localhost:5433" in status.message
    assert "Start the PostgreSQL service" in status.hint


# --------------------------------------------------------------------------- #
# Error diagnosis
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "message, expected",
    [
        ('password authentication failed for user "postgres"', "Password authentication failed"),
        ('role "postgres" does not exist', "role 'postgres' does not exist"),
        ('database "cricket_analytics" does not exist', "does not exist yet"),
        ("could not connect to server: Connection refused", "No PostgreSQL server answered"),
        ("timeout expired", "timed out"),
        ("something unexpected", "Could not connect"),
    ],
)
def test_diagnose_error_messages(message, expected):
    text, hint = diagnose_error(FakePgError(message), _settings())
    assert expected in text
    assert hint


def test_diagnose_error_uses_pgcode_when_text_is_unhelpful():
    text, _ = diagnose_error(FakePgError("weird driver message", pgcode="28P01"), _settings())
    assert "Password authentication failed" in text


# --------------------------------------------------------------------------- #
# Database creation
# --------------------------------------------------------------------------- #
def test_ensure_database_reports_existing_database():
    created, message = ensure_database(_settings(), connect=lambda config: FakeConnection())
    assert created is False
    assert "already exists" in message


def test_ensure_database_creates_when_missing():
    seen: list[str] = []

    def fake_connect(config):
        seen.append(config["dbname"])
        if config["dbname"] == "cricket_analytics":
            raise FakePgError('FATAL:  database "cricket_analytics" does not exist', "3D000")
        return FakeConnection()

    created, message = ensure_database(_settings(), connect=fake_connect)
    assert created is True
    assert "Created database" in message
    assert seen == ["cricket_analytics", "postgres"]


def test_ensure_database_raises_on_unrelated_error():
    def fake_connect(config):
        raise FakePgError('password authentication failed for user "postgres"', "28P01")

    with pytest.raises(RuntimeError, match="Password authentication failed"):
        ensure_database(_settings(), connect=fake_connect)


# --------------------------------------------------------------------------- #
# pgAdmin servers.json
# --------------------------------------------------------------------------- #
def test_pgadmin_config_contains_the_connection_and_no_password():
    config = pgadmin_server_config(_settings(db_user="cricket"))
    server = config["Servers"]["1"]
    assert server["Host"] == "localhost"
    assert server["Port"] == 5432
    assert server["Username"] == "cricket"
    assert server["MaintenanceDB"] == "postgres"
    assert server["SSLMode"] == "prefer"
    assert "secret" not in json.dumps(config)          # password never written
    assert "Password" not in json.dumps(config)


def test_pgadmin_config_uses_sslmode_when_set():
    server = pgadmin_server_config(_settings(db_sslmode="require"))["Servers"]["1"]
    assert server["SSLMode"] == "require"


def test_write_pgadmin_config(tmp_path: Path):
    path = write_pgadmin_config(_settings(), tmp_path / "servers.json")
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["Servers"]["1"]["Name"].startswith("Cricket Analytics")
    assert "secret" not in path.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# .env editing
# --------------------------------------------------------------------------- #
def test_upsert_env_file_updates_existing_keys_and_keeps_the_rest(tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text(
        "# my settings\n"
        "CRICKET_API_KEY=cdb_live_keepme\n"
        "DB_HOST=localhost\n"
        "DB_PASSWORD=old-password\n"
        "MAX_MATCHES=12\n",
        encoding="utf-8",
    )
    upsert_env_file(env, {"DB_HOST": "db.local", "DB_PASSWORD": "new-pass", "DB_PORT": "6543"})
    text = env.read_text(encoding="utf-8")

    assert "CRICKET_API_KEY=cdb_live_keepme" in text      # untouched
    assert "MAX_MATCHES=12" in text
    assert "# my settings" in text
    assert "DB_HOST=db.local" in text
    assert "DB_PASSWORD=new-pass" in text
    assert "old-password" not in text
    assert "DB_PORT=6543" in text                          # appended because missing


def test_upsert_env_file_creates_the_file(tmp_path: Path):
    env = tmp_path / ".env"
    upsert_env_file(env, {"DB_HOST": "localhost", "DB_PASSWORD": "pw"})
    assert env.read_text(encoding="utf-8").strip().endswith("DB_PASSWORD=pw")


def test_ensure_env_file_copies_the_example(tmp_path: Path):
    project = tmp_path
    (project / ".env.example").write_text("DB_HOST=localhost\n", encoding="utf-8")
    settings = Settings(project_root=project)
    path = ensure_env_file(settings)
    assert path.name == ".env"
    assert path.read_text(encoding="utf-8") == "DB_HOST=localhost\n"


def test_ensure_env_file_keeps_an_existing_file(tmp_path: Path):
    (tmp_path / ".env").write_text("DB_HOST=mine\n", encoding="utf-8")
    settings = Settings(project_root=tmp_path)
    path = ensure_env_file(settings)
    assert path.read_text(encoding="utf-8") == "DB_HOST=mine\n"


# --------------------------------------------------------------------------- #
# Display helpers
# --------------------------------------------------------------------------- #
def test_mask_secret_never_shows_the_whole_password():
    assert mask_secret(None) == "<not set>"
    masked = mask_secret("Postgresqlroot")
    assert masked.startswith("Po")
    assert "stgresqlroot" not in masked


def test_connection_lines_are_pgadmin_ready_and_masked():
    lines = "\n".join(connection_lines(_settings(db_user="cricket", db_name="cricket_db")))
    assert "Host            : localhost" in lines
    assert "Port            : 5432" in lines
    assert "Database        : cricket_db" in lines
    assert "Username        : cricket" in lines
    assert "secret" not in lines
