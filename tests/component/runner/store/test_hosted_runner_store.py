"""The hosted-runner adapter and the runner admission: append-only facts, state from the newest fact, an admission
written whole or not at all, and one retired fact however many retirers race."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa

from tests.support.hosting_units import (
    admit_runner,
    append_hosted_fact,
    host_in_unit,
    host_transactions,
    locked_unit,
    runner_join,
)
from tests.support.runner_fakes import make_store, runner_store_errors
from tests.support.scaffolding import capture_statements
from tests.support.straddle import read_straddling
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.secrets.sealing import SealedValue
from winter_fleet.foundation.settings_record.vocabulary import Entry
from winter_fleet.runner.hosting.model import CLI, OPERATOR, SEED, HostedRunnerOp, HostingFact, RunnerAdmission
from winter_fleet.runner.hosting.names import RecordedName
from winter_fleet.runner.hosting.retirement import HubNoticedRetirement, RetirementNotices
from winter_fleet.runner.hosting.roster import HostRoster, HostRosterReader
from winter_fleet.runner.hosting.service import HostedRunnerService, NewRunner
from winter_fleet.runner.hub.client import HostRefused, IssuedIdentity, RetiredHostRunner
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.store import schema
from winter_fleet.runner.store.internal.host_hosted_runner_store import HostHostedRunnerStore
from winter_fleet.runner.store.internal.host_hub_token_store import HostHubTokenStore
from winter_fleet.runner.store.internal.host_runner_audit import RunnerAudit
from winter_fleet.runner.store.runner_bound import AdmittedRunners, RunnerBoundConnections
from winter_fleet.runner.store.runner_guard import GUARD_ENVIRONMENT_VARIABLE, install_runner_guard
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.store.wiring import settings_adapters

_AT = datetime(2026, 11, 19, tzinfo=UTC)
_SEEDED = HostingFact(actor=SEED, door=SEED, at=_AT)
_TOKEN = SealedValue(key_id="k1", ciphertext=b"cipher", nonce=b"nonce")


def _url(tmp_path: Path) -> str:
    return f"sqlite:///{tmp_path / 'host.db'}"


def _admit(url: str, admission: RunnerAdmission) -> None:
    admit_runner(make_store(url).engine, admission, _TOKEN, FixedClock(_AT))


class _MintingHub:
    """The hub minting ``runner_id`` for any add, and retiring any runner."""

    def __init__(self, runner_id: str) -> None:
        self._runner_id = runner_id

    def add_runner(self, name: str, *, projects: tuple[str, ...] | None = None) -> IssuedIdentity | HostRefused:
        return IssuedIdentity(runner_id=self._runner_id, runner_name=name, token="tok")

    def retire_runner(self, runner_id: str, *, force: bool = False) -> RetiredHostRunner | HostRefused:
        return RetiredHostRunner(runner_id=runner_id, released_chunk_ids=())


class _RetiringWhileNoticed(_MintingHub):
    """A hub whose retire answers only once the hub-noticed retirement has committed."""

    def __init__(self, asked: threading.Event, recorded: threading.Event) -> None:
        super().__init__("rn_day")
        self._asked = asked
        self._recorded = recorded

    def retire_runner(self, runner_id: str, *, force: bool = False) -> RetiredHostRunner | HostRefused:
        self._asked.set()
        assert self._recorded.wait(5)
        return super().retire_runner(runner_id, force=force)


class _Judged:
    def problems(self, name: str, entries: Mapping[str, Entry]) -> Mapping[str, str]:
        return {}


class _Unnamed:
    def names_of(self, runner_ids: Sequence[str]) -> Mapping[str, str]:
        return {runner_id: runner_id for runner_id in runner_ids}

    def declared_names(self) -> frozenset[str]:
        return frozenset()


class _Sealer:
    def ready(self) -> _Sealer:
        return self

    def seal_first(self, runner_id: str, token: str) -> SealedValue:
        return _TOKEN


def _service(url: str, runner_id: str) -> HostedRunnerService:
    """The host's runner service over the store at ``url``, its hub minting ``runner_id``."""
    engine = make_store(url).engine
    connections = RunnerStoreConnections(engine, runner_store_errors())
    return HostedRunnerService(
        hosted=HostHostedRunnerStore(connections),
        admitted=AdmittedRunners(
            lambda bound: settings_adapters(
                RunnerBoundConnections(engine, runner_store_errors(), bound), FixedClock(_AT)
            )
        ),
        stored_names=RunnerAudit(connections),
        hub_tokens=HostHubTokenStore(connections),
        transactions=host_transactions(connections),
        settings=_Judged(),
        names=_Unnamed(),
        tokens=_Sealer(),
        hub=_MintingHub(runner_id),
        clock=FixedClock(_AT),
    )


def _added(runner_id: str, name: str) -> RunnerAdmission:
    return RunnerAdmission(
        identity=RunnerIdentity(runner_id, name, _AT),
        entries={"name": Entry(name), "projects": Entry(["web"])},
        actor="ada",
        door="api",
        at=_AT,
    )


def _count(url: str, table: sa.Table) -> int:
    with make_store(url).engine.connect() as conn:
        return int(conn.execute(sa.text(f"SELECT count(*) FROM {table.name}")).scalar_one())


def test_hosting_writes_a_row_and_an_added_fact_once_and_never_brings_a_retired_runner_back(tmp_path: Path) -> None:
    connections = make_store(_url(tmp_path)).connections
    hosted = HostHostedRunnerStore(connections)
    assert host_in_unit(connections, ["rn_a", "rn_b"], _SEEDED) == ("rn_a", "rn_b")
    assert host_in_unit(connections, ["rn_a"], _SEEDED) == ()
    later = HostingFact(actor=OPERATOR, door=CLI, at=_AT + timedelta(hours=1))
    append_hosted_fact(connections, "rn_b", HostedRunnerOp.RETIRED, later)

    assert host_in_unit(connections, ["rn_b"], later) == ()
    assert hosted.hosted_runner_ids() == {"rn_a", "rn_b"}
    assert hosted.active() == ("rn_a",)
    assert hosted.retired() == {"rn_b"}
    assert [(fact.op, fact.door, fact.recorded_at) for fact in hosted.facts("rn_b")] == [
        (HostedRunnerOp.ADDED, SEED, _AT),
        (HostedRunnerOp.RETIRED, CLI, later.at),
    ]
    assert hosted.facts("rn_never") == ()


def test_active_runners_keep_the_order_they_were_first_hosted(tmp_path: Path) -> None:
    connections = make_store(_url(tmp_path)).connections
    host_in_unit(connections, ["rn_z"], _SEEDED)
    host_in_unit(connections, ["rn_a"], HostingFact(actor=OPERATOR, door=CLI, at=_AT + timedelta(minutes=1)))
    assert HostHostedRunnerStore(connections).active() == ("rn_z", "rn_a")


def test_an_add_writes_the_runner_and_host_halves_together(tmp_path: Path) -> None:
    url = _url(tmp_path)
    added = _service(url, "rn_new").add(
        NewRunner("night-1", ("web",), {"projects": Entry(["web"])}), actor="ada", door="api"
    )
    assert added.runner_id == "rn_new"

    hosted = HostHostedRunnerStore(make_store(url).connections)
    assert hosted.active() == ("rn_new",)
    assert [(fact.actor, fact.door) for fact in hosted.facts("rn_new")] == [("ada", "api")]
    with make_store(url).engine.connect() as conn:
        assert conn.execute(sa.text("SELECT runner_name FROM runner_identity")).scalar_one() == "night-1"
        assert conn.execute(sa.text("SELECT revision FROM runner_settings")).scalar_one() == 1
        assert set(conn.execute(sa.text("SELECT key FROM runner_setting_entries")).scalars()) == {"name", "projects"}
        assert conn.execute(sa.text("SELECT op FROM runner_setting_changes")).scalar_one() == "create"
        assert conn.execute(sa.text("SELECT revision FROM runner_hub_tokens")).scalar_one() == 1


def test_an_admission_that_fails_part_way_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    url = _url(tmp_path)

    def refuse(*_args: object, **_kwargs: object) -> bool:
        raise RuntimeError("the token write failed")

    monkeypatch.setattr(HostHubTokenStore, "seal_if_absent", refuse)
    with pytest.raises(RuntimeError):
        _service(url, "rn_new").add(
            NewRunner("night-1", ("web",), {"projects": Entry(["web"])}), actor="ada", door="api"
        )

    for table in (
        schema.runner_identity,
        schema.runner_settings,
        schema.runner_setting_entries,
        schema.runner_setting_changes,
        schema.hosted_runners,
        schema.hosted_runner_facts,
        schema.runner_hub_tokens,
    ):
        assert _count(url, table) == 0, table.name


def test_a_join_on_a_store_hosting_none_takes_up_the_runners_it_already_names(tmp_path: Path) -> None:
    url = _url(tmp_path)
    make_store(url, "rn_old").record_runner_identity(RunnerIdentity("rn_old", "old", _AT))

    joined = HostingFact(actor=OPERATOR, door=CLI, at=_AT)
    join = runner_join(make_store(url).engine, FixedClock(_AT))
    assert join.record(RunnerIdentity("rn_new", "new", _AT), joined, _TOKEN)
    assert not join.record(RunnerIdentity("rn_new", "new", _AT), joined, _TOKEN)

    hosted = HostHostedRunnerStore(make_store(url).connections)
    assert set(hosted.active()) == {"rn_new", "rn_old"}
    assert [fact.door for fact in hosted.facts("rn_old")] == [SEED]
    assert [fact.door for fact in hosted.facts("rn_new")] == [CLI]


def test_the_admission_passes_the_runner_statement_guard(tmp_path: Path) -> None:
    assert install_runner_guard({GUARD_ENVIRONMENT_VARIABLE: "1"})
    url = _url(tmp_path)
    make_store(url, "rn_other").record_runner_identity(RunnerIdentity("rn_other", "other", _AT))
    _service(url, "rn_new").add(NewRunner("night-1", ("web",)), actor="ada", door="api")
    assert HostHostedRunnerStore(make_store(url).connections).hosted_runner_ids() == {"rn_other", "rn_new"}


def test_all_hosted_reads_every_runner_with_its_facts_in_the_order_it_was_first_hosted(tmp_path: Path) -> None:
    connections = make_store(_url(tmp_path)).connections
    hosted = HostHostedRunnerStore(connections)
    host_in_unit(connections, ["rn_z"], _SEEDED)
    later = HostingFact(actor=OPERATOR, door=CLI, at=_AT + timedelta(minutes=1))
    host_in_unit(connections, ["rn_a"], later)
    append_hosted_fact(connections, "rn_z", HostedRunnerOp.RETIRED, later)

    everyone = hosted.all_hosted()

    assert [runner.runner_id for runner in everyone] == ["rn_z", "rn_a"]
    assert [fact.op for fact in everyone[0].facts] == [HostedRunnerOp.ADDED, HostedRunnerOp.RETIRED]
    assert everyone[0].facts == hosted.facts("rn_z")
    assert everyone[1].facts == hosted.facts("rn_a")

    (tmp_path / "empty").mkdir()
    assert HostHostedRunnerStore(make_store(_url(tmp_path / "empty")).connections).all_hosted() == ()


def test_all_hosted_never_mixes_a_roster_replaced_between_its_reads(tmp_path: Path) -> None:
    store = make_store(_url(tmp_path))
    hosted = HostHostedRunnerStore(store.connections)
    host_in_unit(store.connections, ["rn_out"], _SEEDED)
    before = hosted.all_hosted()

    def replace_the_runner() -> None:
        with store.engine.begin() as conn:
            conn.execute(schema.hosted_runner_facts.delete())
            conn.execute(schema.hosted_runners.delete())
            conn.execute(schema.hosted_runners.insert().values(runner_id="rn_in", added_at=_AT, added_by=SEED))
            conn.execute(
                schema.hosted_runner_facts.insert().values(
                    runner_id="rn_in", recorded_at=_AT, op=str(HostedRunnerOp.ADDED), actor=SEED, door=SEED
                )
            )

    straddled = read_straddling(store.engine, hosted.all_hosted, after="FROM hosted_runners", write=replace_the_runner)

    assert straddled == before
    assert [runner.runner_id for runner in hosted.all_hosted()] == ["rn_in"]


def _reader_roster(url: str) -> HostRoster:
    store = make_store(url)
    return HostRosterReader(HostHostedRunnerStore(store.connections), RunnerAudit(store.connections)).read()


def test_the_host_roster_reads_names_hosting_and_the_store_doors_once(tmp_path: Path) -> None:
    url = _url(tmp_path)
    _admit(url, _added("rn_added", "added"))
    connections = make_store(url).connections
    host_in_unit(connections, ["rn_file"], _SEEDED)
    append_hosted_fact(connections, "rn_file", HostedRunnerOp.RETIRED, HostingFact(actor=OPERATOR, door=CLI, at=_AT))

    roster = _reader_roster(url)

    assert roster.named == ("rn_added",)
    assert roster.hosted == {"rn_added", "rn_file"}
    assert roster.active == ("rn_added",)
    assert roster.retired == {"rn_file"}
    assert roster.name_of("rn_added") == "added"
    assert roster.name_of("rn_file") == "rn_file"
    assert roster.through_a_door() == {"rn_added", "rn_file"}


def test_the_roster_reader_reads_afresh_at_each_read(tmp_path: Path) -> None:
    url = _url(tmp_path)
    store = make_store(url)
    hosted = HostHostedRunnerStore(store.connections)
    reader = HostRosterReader(hosted, RunnerAudit(store.connections))
    assert reader.read().hosted == frozenset()

    host_in_unit(store.connections, ["rn_file"], _SEEDED)

    assert reader.read().hosted == {"rn_file"}


def test_the_audit_reads_recorded_names_unjudged(tmp_path: Path) -> None:
    url = _url(tmp_path)
    _admit(url, _added("rn_blank", "  "))
    _admit(url, _added("rn_named", "named"))

    audit = RunnerAudit(make_store(url).connections)
    recorded = audit.recorded_names()

    assert recorded == {"rn_blank": RecordedName("  ", "  "), "rn_named": RecordedName("named", "named")}
    assert _reader_roster(url).name_of("rn_blank") == "rn_blank"


def _hosting_statements(tmp_path: Path, size: int, *, hosted_first: bool) -> tuple[int, int]:
    """The reads and the writes hosting ``size`` runners issues — every one already hosted, or none."""
    store = make_store(f"sqlite:///{tmp_path / f'hosting-{size}-{hosted_first}.db'}")
    hosted = HostHostedRunnerStore(store.connections)
    runner_ids = [f"rn_{n}" for n in range(size)]
    if hosted_first:
        host_in_unit(store.connections, runner_ids, _SEEDED)
    with locked_unit(store.connections) as unit, capture_statements(store.engine) as statements:
        hosted.host(runner_ids, _SEEDED, alongside=(), transaction=unit)
    writes = sum(1 for sql, _ in statements if sql.lstrip().upper().startswith("INSERT"))
    return len(statements) - writes, writes


def test_hosting_already_hosted_runners_issues_a_flat_statement_count(tmp_path: Path) -> None:
    assert _hosting_statements(tmp_path, 1, hosted_first=True) == _hosting_statements(tmp_path, 8, hosted_first=True)


def test_hosting_new_runners_keeps_its_reads_flat_and_grows_only_its_writes(tmp_path: Path) -> None:
    few_reads, few_writes = _hosting_statements(tmp_path, 1, hosted_first=False)
    many_reads, many_writes = _hosting_statements(tmp_path, 8, hosted_first=False)
    assert few_reads == many_reads
    assert (few_writes, many_writes) == (2, 16)


def test_an_operator_retire_and_a_hub_noticed_retirement_racing_append_one_retired_fact(tmp_path: Path) -> None:
    url = _url(tmp_path)
    _admit(url, _added("rn_day", "day-1"))
    store = make_store(url)
    noticed = HubNoticedRetirement(
        "rn_day",
        HostHostedRunnerStore(store.connections),
        host_transactions(store.connections),
        FixedClock(_AT),
        RetirementNotices(),
    )
    recorded = threading.Event()
    asked = threading.Event()
    service = replace(_service(url, "rn_day"), hub=_RetiringWhileNoticed(asked, recorded))
    held = service.held("rn_day")
    assert held is not None
    failures: list[BaseException] = []

    def run(retire: Callable[[], object], done: threading.Event | None) -> None:
        try:
            retire()
        except BaseException as exc:
            failures.append(exc)
        finally:
            if done is not None:
                done.set()

    def notice() -> None:
        assert asked.wait(5)
        noticed.record_retired()

    # The hub-noticed retirement commits while the operator's hub call is in flight, so the operator's append
    # runs second and must find the fact already recorded.
    threads = [
        threading.Thread(target=run, args=(lambda: service.retire(held, force=False, actor="ada", door=CLI), None)),
        threading.Thread(target=run, args=(notice, recorded)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert failures == []
    assert [fact.op for fact in HostHostedRunnerStore(store.connections).facts("rn_day")] == [
        HostedRunnerOp.ADDED,
        HostedRunnerOp.RETIRED,
    ]
