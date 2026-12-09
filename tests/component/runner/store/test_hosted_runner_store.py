"""The hosted-runner adapter and the runner admission: append-only facts, state from the newest fact, and an
admission written whole or not at all."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa

from blizzard.foundation.clock import FixedClock
from blizzard.foundation.secrets.sealing import SealedValue
from blizzard.foundation.settings_record.vocabulary import Entry
from blizzard.runner.hosting.model import CLI, OPERATOR, SEED, HostedRunnerOp, HostingFact, RunnerAdmission
from blizzard.runner.hosting.names import RecordedName
from blizzard.runner.hosting.ports import IRunnerAdmission
from blizzard.runner.hosting.roster import HostRoster, HostRosterReader
from blizzard.runner.hub.identity import RunnerIdentity
from blizzard.runner.store import schema
from blizzard.runner.store.internal.host_hosted_runner_store import HostHostedRunnerStore
from blizzard.runner.store.internal.host_hub_token_store import HostHubTokenStore
from blizzard.runner.store.internal.host_runner_audit import RunnerAudit
from blizzard.runner.store.runner_guard import GUARD_ENVIRONMENT_VARIABLE, install_runner_guard
from blizzard.runner.store.scoped import RunnerStoreConnections
from blizzard.runner.store.wiring import runner_admission_store
from tests.support.runner_fakes import make_store, runner_store_errors
from tests.support.scaffolding import capture_statements
from tests.support.straddle import read_straddling

_AT = datetime(2026, 11, 19, tzinfo=UTC)
_SEEDED = HostingFact(actor=SEED, door=SEED, at=_AT)
_TOKEN = SealedValue(key_id="k1", ciphertext=b"cipher", nonce=b"nonce")


def _url(tmp_path: Path) -> str:
    return f"sqlite:///{tmp_path / 'host.db'}"


def _admission(url: str, runner_id: str) -> IRunnerAdmission:
    return runner_admission_store(
        RunnerStoreConnections(make_store(url).engine, runner_store_errors(), runner_id), FixedClock(_AT)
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
    hosted = HostHostedRunnerStore(make_store(_url(tmp_path)).connections)
    assert hosted.host(["rn_a", "rn_b"], _SEEDED) == ("rn_a", "rn_b")
    assert hosted.host(["rn_a"], _SEEDED) == ()
    later = HostingFact(actor=OPERATOR, door=CLI, at=_AT + timedelta(hours=1))
    hosted.append_fact("rn_b", HostedRunnerOp.RETIRED, later)

    assert hosted.host(["rn_b"], later) == ()
    assert hosted.hosted_runner_ids() == {"rn_a", "rn_b"}
    assert hosted.active() == ("rn_a",)
    assert hosted.retired() == {"rn_b"}
    assert [(fact.op, fact.door, fact.recorded_at) for fact in hosted.facts("rn_b")] == [
        (HostedRunnerOp.ADDED, SEED, _AT),
        (HostedRunnerOp.RETIRED, CLI, later.at),
    ]
    assert hosted.facts("rn_never") == ()


def test_active_runners_keep_the_order_they_were_first_hosted(tmp_path: Path) -> None:
    hosted = HostHostedRunnerStore(make_store(_url(tmp_path)).connections)
    hosted.host(["rn_z"], _SEEDED)
    hosted.host(["rn_a"], HostingFact(actor=OPERATOR, door=CLI, at=_AT + timedelta(minutes=1)))
    assert hosted.active() == ("rn_z", "rn_a")


def test_an_admission_writes_the_runner_and_host_halves_together(tmp_path: Path) -> None:
    url = _url(tmp_path)
    _admission(url, "rn_new").admit(_added("rn_new", "night-1"), _TOKEN)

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

    monkeypatch.setattr(HostHubTokenStore, "seal_admitted_locked", refuse)
    with pytest.raises(RuntimeError):
        _admission(url, "rn_new").admit(_added("rn_new", "night-1"), _TOKEN)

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
    _admission(url, "rn_new").record_joined(RunnerIdentity("rn_new", "new", _AT), joined)
    _admission(url, "rn_new").record_joined(RunnerIdentity("rn_new", "new", _AT), joined)

    hosted = HostHostedRunnerStore(make_store(url).connections)
    assert set(hosted.active()) == {"rn_new", "rn_old"}
    assert [fact.door for fact in hosted.facts("rn_old")] == [SEED]
    assert [fact.door for fact in hosted.facts("rn_new")] == [CLI]


def test_the_admission_passes_the_runner_statement_guard(tmp_path: Path) -> None:
    assert install_runner_guard({GUARD_ENVIRONMENT_VARIABLE: "1"})
    url = _url(tmp_path)
    make_store(url, "rn_other").record_runner_identity(RunnerIdentity("rn_other", "other", _AT))
    _admission(url, "rn_new").admit(_added("rn_new", "night-1"), _TOKEN)
    assert HostHostedRunnerStore(make_store(url).connections).hosted_runner_ids() == {"rn_other", "rn_new"}


def test_all_hosted_reads_every_runner_with_its_facts_in_the_order_it_was_first_hosted(tmp_path: Path) -> None:
    hosted = HostHostedRunnerStore(make_store(_url(tmp_path)).connections)
    hosted.host(["rn_z"], _SEEDED)
    later = HostingFact(actor=OPERATOR, door=CLI, at=_AT + timedelta(minutes=1))
    hosted.host(["rn_a"], later)
    hosted.append_fact("rn_z", HostedRunnerOp.RETIRED, later)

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
    hosted.host(["rn_out"], _SEEDED)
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
    _admission(url, "rn_added").admit(_added("rn_added", "added"), _TOKEN)
    hosted = HostHostedRunnerStore(make_store(url).connections)
    hosted.host(["rn_file"], _SEEDED)
    hosted.append_fact("rn_file", HostedRunnerOp.RETIRED, HostingFact(actor=OPERATOR, door=CLI, at=_AT))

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

    hosted.host(["rn_file"], _SEEDED)

    assert reader.read().hosted == {"rn_file"}


def test_the_audit_reads_recorded_names_unjudged(tmp_path: Path) -> None:
    url = _url(tmp_path)
    _admission(url, "rn_blank").admit(_added("rn_blank", "  "), _TOKEN)
    _admission(url, "rn_named").admit(_added("rn_named", "named"), _TOKEN)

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
        hosted.host(runner_ids, _SEEDED)
    with capture_statements(store.engine) as statements:
        hosted.host(runner_ids, _SEEDED)
    writes = sum(1 for sql, _ in statements if sql.lstrip().upper().startswith("INSERT"))
    return len(statements) - writes, writes


def test_hosting_already_hosted_runners_issues_a_flat_statement_count(tmp_path: Path) -> None:
    assert _hosting_statements(tmp_path, 1, hosted_first=True) == _hosting_statements(tmp_path, 8, hosted_first=True)


def test_hosting_new_runners_keeps_its_reads_flat_and_grows_only_its_writes(tmp_path: Path) -> None:
    few_reads, few_writes = _hosting_statements(tmp_path, 1, hosted_first=False)
    many_reads, many_writes = _hosting_statements(tmp_path, 8, hosted_first=False)
    assert few_reads == many_reads
    assert (few_writes, many_writes) == (2, 16)
