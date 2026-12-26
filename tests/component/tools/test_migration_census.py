"""The census reconciles real pytest and xdist runs."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support.migrations.census import ROOTS
from tests.support.migrations.store_backends import BACKEND_ENV
from tests.support.repo_files import repo_root

HUB = "src/winter_fleet/hub/store/migrations/tests/20200101_0000_old_test.py::test_case"


@pytest.mark.parametrize(
    ("options", "paths", "message"),
    [
        (["--deselect", HUB], list(ROOTS), "requires an unfiltered execution"),
        (["--ignore", HUB.split("::")[0]], list(ROOTS), "requires an unfiltered execution"),
        (["-k", "case"], list(ROOTS), "requires an unfiltered execution"),
        (["-n", "2", "-k", "case"], list(ROOTS), "requires an unfiltered execution"),
        ([], [HUB.split("::")[0], ROOTS[1]], "requires both complete shipped migration test directories"),
    ],
)
def test_census_rejects_filtered_runs_before_opening_a_database(
    options: list[str], paths: list[str], message: str
) -> None:
    env = dict(os.environ)
    env.pop(BACKEND_ENV, None)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--migration-census", *options, *paths],
        cwd=repo_root(),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert message in result.stderr


@pytest.mark.parametrize("workers", [0, 2])
@pytest.mark.parametrize(
    "scenario",
    [
        "complete",
        "missing",
        "skipped",
        "worker_failure",
        "different",
        "wrong",
        "unopened",
        "collision",
        "neutral_open",
        "peers",
    ],
)
def test_real_collection_pairs_cartesian_variants(tmp_path: Path, workers: int, scenario: str) -> None:
    if not workers and scenario in ("worker_failure", "different"):
        pytest.skip("worker-specific scenario")
    (tmp_path / "conftest.py").write_text(
        """
import os
import pytest
from tests.support.migrations.census import MigrationCensus

def pytest_configure(config):
    config.pluginmanager.register(MigrationCensus())

def pytest_generate_tests(metafunc):
    if "store_backend" in metafunc.fixturenames:
        metafunc.parametrize("store_backend", ["sqlite", "postgres"], indirect=True)

@pytest.fixture
def store_backend(request):
    return request.param

def pytest_collection_modifyitems(items):
    if os.environ.get("SCENARIO") == "missing":
        items[:] = [item for item in items if not (
            "hub/store/" in item.nodeid and "[postgres-left-first]" in item.nodeid
        )]
    if os.environ.get("SCENARIO") == "different" and os.environ.get("PYTEST_XDIST_WORKER") == "gw1":
        for item in items:
            if "hub/store/" in item.nodeid:
                item.add_marker(pytest.mark.migration_no_store(reason="different worker"))
                break
"""
    )
    source = """
import pytest
import os
import sqlalchemy as sa

ids = ["b-c", "c"] if os.environ.get("SCENARIO") == "collision" else ["first", "second"]
values = ["a", "a-b"] if os.environ.get("SCENARIO") == "collision" else ["left", "right"]
@pytest.mark.parametrize("a", [pytest.param(1, id=ids[0]), pytest.param(1, id=ids[1])])
@pytest.mark.parametrize("b", values)
def test_variants(store_backend, a, b):
    if os.environ.get("SCENARIO") != "unopened":
        engine = sa.create_engine("sqlite://")
        if store_backend == "postgres" and os.environ.get("SCENARIO") != "wrong":
            engine.dialect.name = "postgresql"
        with engine.connect():
            pass
        engine.dispose()
        if store_backend == "postgres" and os.environ.get("SCENARIO") == "peers":
            peer = sa.create_engine("sqlite://")
            with peer.connect():
                pass
            peer.dispose()
    if store_backend == "postgres" and a == 1 and b == "left":
        if os.environ.get("SCENARIO") == "skipped":
            pytest.skip("deliberate")
        if os.environ.get("SCENARIO") == "worker_failure":
            os._exit(1)

@pytest.mark.migration_no_store(reason="metadata only")
def test_metadata():
    if os.environ.get("SCENARIO") == "neutral_open":
        engine = sa.create_engine("sqlite://")
        with engine.connect():
            pass
        engine.dispose()
"""
    for root in ROOTS:
        directory = tmp_path / root
        directory.mkdir(parents=True)
        (directory / f"test_{'hub' if 'hub' in root else 'runner'}_variants.py").write_text(source)
    env = dict(os.environ, PYTHONPATH=str(repo_root()), PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", SCENARIO=scenario)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "xdist.plugin", "-n", str(workers), *ROOTS],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if scenario != "complete":
        assert result.returncode != 0
        expected = {
            "missing": "missing or duplicate backend leg",
            "skipped": "not passed:",
            "worker_failure": "did not finish census",
            "different": "census inventory differs",
            "wrong": "backend evidence mismatch",
            "unopened": "backend evidence mismatch",
            "collision": "duplicate node ID",
            "neutral_open": "backend evidence mismatch",
            "peers": "backend evidence mismatch",
        }
        assert expected[scenario] in result.stdout, result.stdout + result.stderr
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert "18 passed" in result.stdout
        for store in ("hub", "runner"):
            for backend in ("sqlite", "postgres"):
                assert f"tally: {store} on {backend}: 4 passed" in result.stdout


@pytest.mark.parametrize("workers", [0, 2])
@pytest.mark.parametrize("scenario", ["complete", "outside", "call", "marker", "xfail", "module", "census"])
def test_skip_refusal_fails_a_skipped_backend_case(tmp_path: Path, workers: int, scenario: str) -> None:
    (tmp_path / "conftest.py").write_text(
        """
from tests.support.migrations import store_backends

store_backends.select_backends = lambda *args, **kwargs: store_backends.Selection(
    tuple(store_backends.Backend), "unused"
)
pytest_plugins = ("tests.support.migrations.store_backends",)
"""
    )
    (tmp_path / "test_cases.py").write_text(
        """
import os
import pytest

SCENARIO = os.environ["SCENARIO"]

def test_called(store_backend):
    if SCENARIO == "call" and store_backend == "postgres":
        pytest.skip("deliberate")
    if SCENARIO == "xfail" and store_backend == "postgres":
        pytest.xfail("deliberate")

@pytest.mark.skipif(SCENARIO == "marker", reason="deliberate")
def test_marked(store_backend):
    pass

@pytest.mark.migration_backend_only("postgres", reason="one backend")
def test_classified(store_backend):
    assert store_backend == "postgres"

def test_skipped_without_a_store():
    pytest.skip("not a backend case")
"""
    )
    (tmp_path / "test_optional.py").write_text(
        """
import os
import pytest

if os.environ["SCENARIO"] == "module":
    pytest.skip("deliberate", allow_module_level=True)
"""
    )
    for root in ROOTS:
        directory = tmp_path / root
        directory.mkdir(parents=True)
        (directory / f"test_{root.split('/')[2]}.py").write_text(
            """
import pytest
import sqlalchemy as sa

def test_inside(store_backend):
    if store_backend == "postgres":
        pytest.skip("deliberate")
    with sa.create_engine("sqlite://").connect():
        pass
"""
        )
    if scenario == "census":
        selection = ["--migration-census", *ROOTS]
    elif scenario == "complete":
        selection = ["test_cases.py"]
    else:
        selection = ["-m", "store_backends", *(f"--deselect={root}" for root in ROOTS)]
    env = dict(os.environ, PYTHONPATH=str(repo_root()), PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", SCENARIO=scenario)
    env["BLIZZARD_RUN_RETIRED_MIGRATION_TESTS"] = "1"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "xdist.plugin",
            "-n",
            str(workers),
            "--refuse-store-backend-skips",
            *selection,
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if scenario == "complete":
        assert result.returncode == 0, result.stdout + result.stderr
        assert "5 passed, 1 skipped" in result.stdout
    elif scenario == "outside":
        assert result.returncode == 0, result.stdout + result.stderr
        assert "5 passed" in result.stdout
    elif scenario == "census":
        assert result.returncode == pytest.ExitCode.TESTS_FAILED, result.stdout + result.stderr
        for root in ROOTS:
            assert f"ERROR: skipped: {root}test_{root.split('/')[2]}.py::test_inside[postgres]" in result.stdout
    else:
        assert result.returncode == pytest.ExitCode.TESTS_FAILED, result.stdout + result.stderr
        skipped = "test_optional.py" if scenario == "module" else "test_cases.py::test_"
        assert f"ERROR: skipped: {skipped}" in result.stdout
        assert "test_skipped_without_a_store" not in result.stdout


def test_skip_refusal_requires_both_backends() -> None:
    env = dict(os.environ)
    env.pop(BACKEND_ENV, None)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--refuse-store-backend-skips", "-m", "store_backends"],
        cwd=repo_root(),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == pytest.ExitCode.USAGE_ERROR
    assert "requires both store backends" in result.stderr
