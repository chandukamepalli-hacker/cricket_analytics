"""Tests for the configuration layer, especially the pgAdmin connection fields."""

from __future__ import annotations

import pytest

from src.config import Settings, _mask, _mask_database_url


# --------------------------------------------------------------------------- #
# Connection URL built from the five editable fields
# --------------------------------------------------------------------------- #
def test_database_url_is_built_from_parts():
    settings = Settings(db_host="localhost", db_port=5432, db_name="cricket_analytics",
                        db_user="postgres", db_password="postgres")
    assert settings.database_url == (
        "postgresql+psycopg2://postgres:postgres@localhost:5432/cricket_analytics"
    )


def test_password_is_url_encoded():
    settings = Settings(db_user="cricket", db_password="p@ss#word/with space")
    url = settings.database_url
    assert "p%40ss%23word%2Fwith+space" in url
    assert "p@ss#word" not in url


def test_password_can_be_omitted():
    settings = Settings(db_user="postgres", db_password=None)
    assert settings.database_url == "postgresql+psycopg2://postgres@localhost:5432/cricket_analytics"


def test_full_url_override_wins():
    settings = Settings(
        db_password="ignored",
        database_url_override="postgresql+psycopg2://u:p@db.example.com:6543/other",
    )
    assert settings.database_url == "postgresql+psycopg2://u:p@db.example.com:6543/other"


def test_sslmode_is_appended():
    settings = Settings(db_password="x", db_sslmode="require")
    assert settings.database_url.endswith("?sslmode=require")


def test_custom_port_and_host():
    settings = Settings(db_host="192.168.1.10", db_port=6543, db_name="cricket", db_user="admin", db_password="pw")
    assert settings.database_url == "postgresql+psycopg2://admin:pw@192.168.1.10:6543/cricket"


def test_unix_socket_host_uses_the_query_string():
    settings = Settings(db_host="/tmp", db_name="cricket_analytics", db_user="postgres", db_password="pw")
    assert settings.database_url == (
        "postgresql+psycopg2://postgres:pw@/cricket_analytics?host=%2Ftmp"
    )


# --------------------------------------------------------------------------- #
# psycopg2 db_config dict (the shape used in the reference project)
# --------------------------------------------------------------------------- #
def test_db_config_matches_psycopg2_kwargs():
    settings = Settings(db_host="localhost", db_port=5432, db_name="cricket_analytics",
                        db_user="postgres", db_password="secret")
    assert settings.db_config == {
        "host": "localhost",
        "port": 5432,
        "dbname": "cricket_analytics",
        "user": "postgres",
        "password": "secret",
    }


def test_db_config_omits_missing_password():
    settings = Settings(db_user="postgres", db_password=None)
    assert "password" not in settings.db_config


def test_db_config_includes_sslmode_when_set():
    settings = Settings(db_password="x", db_sslmode="require")
    assert settings.db_config["sslmode"] == "require"


def test_maintenance_config_points_at_postgres():
    settings = Settings(db_name="cricket_analytics", db_password="x")
    assert settings.db_config_maintenance["dbname"] == "postgres"
    assert settings.db_config["dbname"] == "cricket_analytics"


# --------------------------------------------------------------------------- #
# from_env
# --------------------------------------------------------------------------- #
def test_from_env_reads_the_db_fields(monkeypatch):
    monkeypatch.setenv("DB_HOST", "db.local")
    monkeypatch.setenv("DB_PORT", "6543")
    monkeypatch.setenv("DB_NAME", "cricket_test")
    monkeypatch.setenv("DB_USER", "cricket_user")
    monkeypatch.setenv("DB_PASSWORD", "s3cret")
    monkeypatch.delenv("DATABASE_URL", raising=False)

    settings = Settings.from_env(data_source="sample")
    assert settings.db_host == "db.local"
    assert settings.db_port == 6543
    assert settings.db_name == "cricket_test"
    assert settings.db_user == "cricket_user"
    assert settings.db_password == "s3cret"
    assert settings.database_url == "postgresql+psycopg2://cricket_user:s3cret@db.local:6543/cricket_test"


def test_from_env_prefers_database_url_when_present(monkeypatch):
    monkeypatch.setenv("DB_PASSWORD", "ignored")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg2://a:b@c:5432/d")
    settings = Settings.from_env(data_source="sample")
    assert settings.database_url == "postgresql+psycopg2://a:b@c:5432/d"


def test_api_source_still_requires_a_key(monkeypatch):
    monkeypatch.delenv("CRICKET_API_KEY", raising=False)
    monkeypatch.delenv("CDB_API_KEY", raising=False)
    with pytest.raises(ValueError, match="CRICKET_API_KEY"):
        Settings.from_env(data_source="api")


def test_database_tools_do_not_need_an_api_key(monkeypatch):
    monkeypatch.delenv("CRICKET_API_KEY", raising=False)
    monkeypatch.delenv("CDB_API_KEY", raising=False)
    settings = Settings.from_env(require_api_key=False)
    assert settings.api_key is None
    assert settings.database_url.startswith("postgresql+psycopg2://")


# --------------------------------------------------------------------------- #
# Secret masking
# --------------------------------------------------------------------------- #
def test_describe_never_reveals_the_password():
    settings = Settings(db_user="postgres", db_password="SuperSecret123")
    description = settings.describe()
    assert "SuperSecret123" not in " ".join(description.values())
    assert "***" in description["db_password"] or "*" in description["db_password"]
    assert description["db_host"] == "localhost"
    assert description["db_name"] == "cricket_analytics"


def test_mask_and_mask_url_helpers():
    assert _mask(None) == "<not set>"
    assert "hidden" in _mask("abcdefghijklmno")
    assert _mask_database_url("postgresql+psycopg2://user:pw@host:5432/db") == (
        "postgresql+psycopg2://user:***@host:5432/db"
    )
