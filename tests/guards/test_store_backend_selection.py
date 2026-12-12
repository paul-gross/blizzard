"""Store-backend selection: what a run asks for is what it gets, or a usage error naming why not."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from tests.support.migrations.store_backends import BACKEND_ENV, POSTGRES_URL_ENV, Backend, Selection, select_backends
from tests.support.repo_files import repo_root

_URL = "postgresql://user:secret@127.0.0.1:1/postgres"


def _available() -> bool:
    return True


def _reachable(url: str) -> None:
    del url


def _select(environ: dict[str, str]) -> Selection:
    return select_backends(environ, driver=_available, probe=_reachable)


def test_unset_selects_sqlite_alone_without_touching_a_server() -> None:
    def refuse(url: str) -> None:
        pytest.fail(f"probed {url}")

    selection = select_backends({POSTGRES_URL_ENV: _URL}, driver=_available, probe=refuse)

    assert selection == Selection((Backend.SQLITE,))


@pytest.mark.parametrize(
    ("requested", "backends"),
    [("postgres", (Backend.POSTGRES,)), ("both", (Backend.SQLITE, Backend.POSTGRES))],
)
def test_a_postgres_mode_selects_its_backends(requested: str, backends: tuple[Backend, ...]) -> None:
    selection = _select({BACKEND_ENV: requested, POSTGRES_URL_ENV: _URL})

    assert selection == Selection(backends, _URL)


def test_an_unknown_backend_is_a_usage_error() -> None:
    with pytest.raises(pytest.UsageError, match=rf"{BACKEND_ENV}='mysql'"):
        _select({BACKEND_ENV: "mysql"})


@pytest.mark.parametrize("requested", ["postgres", "both"])
def test_a_postgres_mode_without_a_url_is_a_usage_error(requested: str) -> None:
    with pytest.raises(pytest.UsageError, match=POSTGRES_URL_ENV):
        _select({BACKEND_ENV: requested})


def test_a_missing_driver_is_a_usage_error() -> None:
    with pytest.raises(pytest.UsageError, match="psycopg"):
        select_backends({BACKEND_ENV: "postgres", POSTGRES_URL_ENV: _URL}, driver=lambda: False, probe=_reachable)


def test_a_server_that_cannot_create_a_database_is_a_usage_error_naming_the_cause() -> None:
    def fail(url: str) -> None:
        raise OSError("permission denied to create database\nSQL: CREATE DATABASE")

    with pytest.raises(pytest.UsageError, match=rf"{POSTGRES_URL_ENV}.*permission denied to create database") as raised:
        select_backends({BACKEND_ENV: "both", POSTGRES_URL_ENV: _URL}, driver=_available, probe=fail)

    assert "secret" not in str(raised.value)


def test_the_session_refuses_an_unknown_backend_before_collecting() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-p", "no:cacheprovider", "tests/guards"],
        cwd=repo_root(),
        env={**os.environ, BACKEND_ENV: "mysql"},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert BACKEND_ENV in result.stderr
