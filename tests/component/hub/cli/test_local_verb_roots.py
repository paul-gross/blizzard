"""Each hub local verb runs from its one local root (component tier, real sqlite stores): the graph it selects, a
carrier input winning over the production default, and the root closed before its engine is disposed — on success, on a
refusal, and on a failure mid-command."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from click.testing import CliRunner, Result
from sqlalchemy.exc import OperationalError

from blizzard.foundation.clock import FixedClock
from blizzard.foundation.registry.internal import translation
from blizzard.foundation.store.engine import create_engine_from_url
from blizzard.hub import process_root
from blizzard.hub import runtime as hub_runtime
from blizzard.hub.cli import hub as hub_group
from blizzard.hub.cli import local_root, local_services
from blizzard.hub.config import HubConfig
from blizzard.hub.domain.config.authoring import ConfigAuthoring
from blizzard.hub.domain.observability.hub_events import HubEventLogService
from blizzard.hub.secrets import ENV_SECRET_KEY, ENV_SECRET_KEY_PREVIOUS, secret_keys_dir
from blizzard.hub.store import schema
from tests.support.config_inputs import hub_local_inputs, hub_migration_runner, init_hub, run_hub_verb
from tests.support.hub_event_rows import hub_event_kinds
from tests.support.scaffolding import hub_scoped

_KEY = base64.b64encode(bytes(range(32))).decode()
_AT = datetime(2026, 10, 6, 9, 0, tzinfo=UTC)
#: The revision before the forge migration, which ``check-forges`` reads.
_BEFORE_FORGES = "20261024_0900_hub_legacy_run"
_BLOCK = """
[[work_source]]
name = "blizzard"
provider = "github"
repo = "paul-gross/blizzard"
token_env = "BZ_SHARED_TOKEN"
"""
_TOKEN_ENVIRON = {"BZ_SHARED_TOKEN": "shared-tok"}


@pytest.fixture(autouse=True)
def _no_ambient_inputs(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (ENV_SECRET_KEY, ENV_SECRET_KEY_PREVIOUS, "BZ_SHARED_TOKEN", "BZ_HUB_DB_URL", "BZ_HUB_DIR"):
        monkeypatch.delenv(name, raising=False)


@dataclass
class _Roots:
    """What the local roots opened and released: each graph built, and the order of closes and disposals."""

    built: list[str] = field(default_factory=list[str])
    events: list[str] = field(default_factory=list[str])


@pytest.fixture
def roots(monkeypatch: pytest.MonkeyPatch) -> _Roots:
    seen = _Roots()
    build = translation.build_container

    def counting(kind: str) -> Callable[..., Any]:
        def built(*args: Any, **kwargs: Any) -> Any:
            owner = build(*args, **kwargs)
            seen.built.append(kind)
            close = owner.close

            def closed(exception: BaseException | None = None) -> None:
                seen.events.append("close")
                close(exception)

            monkeypatch.setattr(owner, "close", closed)
            return owner

        return built

    monkeypatch.setattr(process_root, "build_container", counting("store-backed"))
    monkeypatch.setattr(local_root, "build_container", counting("selected-area"))
    open_store = local_root.open_hub_store

    def opening(url: str) -> Any:
        engine, connections = open_store(url)
        dispose = engine.dispose

        def disposed() -> None:
            seen.events.append("dispose")
            dispose()

        monkeypatch.setattr(engine, "dispose", disposed)
        return engine, connections

    monkeypatch.setattr(local_root, "open_hub_store", opening)
    return seen


def _fail(*_args: object, **_kwargs: object) -> Any:
    raise RuntimeError("mid-command")


def _importable(tmp_path: Path) -> HubConfig:
    config = init_hub(tmp_path / "hub")
    config.config_path.write_text(config.config_path.read_text() + _BLOCK)
    return config


def _pre_forge(tmp_path: Path) -> HubConfig:
    config = init_hub(tmp_path / "hub")
    hub_migration_runner(config).downgrade(_BEFORE_FORGES)
    return config


def _scalars(config: HubConfig, query: sa.Select[Any]) -> list[Any]:
    engine = create_engine_from_url(config.db_url)
    try:
        with engine.connect() as conn:
            return list(conn.execute(hub_scoped(query)).scalars())
    finally:
        engine.dispose()


@dataclass(frozen=True)
class _Verb:
    argv: list[str]
    prepare: Callable[[Path], HubConfig]
    environ: dict[str, str]
    graph: str
    prints: str
    #: What a mid-command failure is planted on.
    breaks: tuple[object, str]


_VERBS = {
    "import-legacy": _Verb(
        ["config", "import-legacy"],
        _importable,
        _TOKEN_ENVIRON,
        "store-backed",
        "imported the legacy configuration",
        (ConfigAuthoring, "import_legacy"),
    ),
    "rotate-key": _Verb(
        ["secret", "rotate-key"],
        _importable,
        {},
        "store-backed",
        "re-sealed 0 secret(s)",
        (local_services, "rotate_keys"),
    ),
    "check-forges": _Verb(
        ["config", "check-forges"],
        _pre_forge,
        {},
        "selected-area",
        "no record the forge migration would refuse",
        (local_services, "read_forge_addresses"),
    ),
}


def _run(verb: _Verb, config: HubConfig) -> Result:
    return run_hub_verb([*verb.argv, "--dir", str(config.root)], environ=verb.environ)


@pytest.mark.parametrize("name", sorted(_VERBS))
def test_a_verb_builds_its_one_selected_graph_and_releases_it_before_the_engine(
    name: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    verb = _VERBS[name]
    config = verb.prepare(tmp_path)
    roots: _Roots = request.getfixturevalue("roots")

    result = _run(verb, config)

    assert result.exit_code == 0, result.output
    assert verb.prints in result.output
    assert roots.built == [verb.graph]
    assert roots.events == ["close", "dispose"]


@pytest.mark.parametrize("name", sorted(_VERBS))
def test_a_mid_command_failure_closes_the_root_and_disposes_the_engine(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    verb = _VERBS[name]
    config = verb.prepare(tmp_path)
    monkeypatch.setattr(*verb.breaks, _fail)
    roots: _Roots = request.getfixturevalue("roots")

    result = _run(verb, config)

    assert isinstance(result.exception, RuntimeError)
    assert str(result.exception) == "mid-command"
    assert roots.events == ["close", "dispose"]


@pytest.mark.parametrize("name", sorted(_VERBS))
def test_a_verb_refused_by_a_precondition_opens_no_root(
    name: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    roots: _Roots = request.getfixturevalue("roots")

    result = run_hub_verb([*_VERBS[name].argv, "--dir", str(tmp_path / "absent")], environ={})

    assert result.exit_code == 1, result.output
    assert "is not an initialized hub runtime" in result.output
    assert roots.built == []
    assert roots.events == []


def test_import_legacy_reads_its_values_and_clock_from_the_carrier(tmp_path: Path) -> None:
    config = _importable(tmp_path)
    argv = ["config", "import-legacy", "--dir", str(config.root)]

    result = CliRunner().invoke(hub_group, argv, obj=hub_local_inputs(_TOKEN_ENVIRON, clock=FixedClock(_AT)))

    assert result.exit_code == 0, result.output
    [imported_at] = _scalars(config, sa.select(schema.config_import_facts.c.imported_at))
    assert imported_at.replace(tzinfo=UTC) == _AT


def test_rotate_key_takes_its_key_source_from_the_carriers_environment(tmp_path: Path) -> None:
    config = init_hub(tmp_path / "hub")
    meta = secret_keys_dir(config.data_dir) / "meta.json"
    before = json.loads(meta.read_text())

    result = run_hub_verb(["secret", "rotate-key", "--dir", str(config.root)], environ={ENV_SECRET_KEY: _KEY})

    assert result.exit_code == 0, result.output
    assert json.loads(meta.read_text()) == before  # an env-keyed rotation mints no generation


def _store_fault(*_args: object, **_kwargs: object) -> Any:
    raise OperationalError("PRAGMA", {}, Exception("disk I/O error"))


@pytest.mark.parametrize("fault", [None, _store_fault], ids=["no-tables", "store-fault"])
def test_check_forges_refuses_a_store_it_cannot_read(
    fault: Callable[..., Any] | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = init_hub(tmp_path / "hub")
    empty = config.root / "empty.db"
    empty.touch()
    if fault is not None:
        monkeypatch.setattr(local_services, "read_forge_addresses", fault)

    result = run_hub_verb(
        ["config", "check-forges", "--dir", str(config.root)], environ={"BZ_HUB_DB_URL": f"sqlite:///{empty}"}
    )

    assert result.exit_code == 1, repr(result.exception)
    assert "cannot read the store's forge addresses" in result.output


def test_check_forges_resolves_its_store_from_the_carriers_environment(tmp_path: Path) -> None:
    config = init_hub(tmp_path / "hub")
    elsewhere = config.root / "elsewhere.db"

    result = run_hub_verb(
        ["config", "check-forges", "--dir", str(config.root)], environ={"BZ_HUB_DB_URL": f"sqlite:///{elsewhere}"}
    )

    assert result.exit_code == 1, result.output
    assert f"holds no store at {elsewhere}" in result.output
    assert not elsewhere.exists()


def test_init_and_migrate_record_each_move_through_one_root_closed_after_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    root = tmp_path / "hub"
    roots: _Roots = request.getfixturevalue("roots")
    record = HubEventLogService.record

    def recorded(self: HubEventLogService, **kwargs: Any) -> Any:
        roots.events.append("record")
        return record(self, **kwargs)

    monkeypatch.setattr(HubEventLogService, "record", recorded)

    initialized = run_hub_verb(["init", str(root)])

    assert initialized.exit_code == 0, initialized.output
    assert roots.built == ["store-backed"]
    assert roots.events == ["record", "close", "dispose"]

    run_hub_verb(["migrate", "--dir", str(root), "--down", "20261018_1200_project_color"])
    roots.built.clear()
    roots.events.clear()
    migrated = run_hub_verb(["migrate", "--dir", str(root)])

    assert migrated.output.endswith("migrated\n")
    assert roots.built == ["store-backed"]
    assert roots.events == ["record", "close", "dispose"]


def test_a_failed_record_still_closes_the_root_and_disposes_the_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    config = init_hub(tmp_path / "hub")
    hub_migration_runner(config).downgrade("20261018_1200_project_color")
    monkeypatch.setattr(HubEventLogService, "record", _fail)
    roots: _Roots = request.getfixturevalue("roots")

    result = run_hub_verb(["migrate", "--dir", str(config.root)])

    assert isinstance(result.exception, RuntimeError)
    assert roots.events == ["close", "dispose"]


def test_init_scaffolds_and_migrates_the_store_the_carriers_environment_names(tmp_path: Path) -> None:
    root = tmp_path / "hub"
    store = root / "named.db"

    result = run_hub_verb(["init", str(root)], environ={"BZ_HUB_DB_URL": f"sqlite:///{store}"})

    assert result.exit_code == 0, result.output
    assert store.exists()
    engine = create_engine_from_url(f"sqlite:///{store}")
    try:
        assert hub_event_kinds(engine).count("hub-migrated") == 1
    finally:
        engine.dispose()


@pytest.mark.parametrize("flags", [["--head"], ["--knows", "20261018_1200_project_color"]])
def test_inspecting_the_migration_tree_opens_no_store(
    flags: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(local_root, "open_hub_store", _fail)
    monkeypatch.setattr(hub_runtime, "create_engine_from_url", _fail)

    result = run_hub_verb(["migrate", "--dir", str(tmp_path / "absent"), *flags])

    assert result.exit_code == 0, repr(result.exception)
