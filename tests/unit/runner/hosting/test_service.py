"""``HostedRunnerService`` over fakes: an add validated before the hub is asked and admitted whole, and a retire asked
of the hub before its fact, a retired runner's retire asking and writing nothing."""

from __future__ import annotations

import threading
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime

import pytest

from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.secrets.sealing import SealedValue
from winter_fleet.foundation.settings_record.vocabulary import Entry
from winter_fleet.runner.hosting.model import (
    API,
    OPERATOR,
    HostedRoster,
    HostedRunner,
    HostedRunnerFact,
    HostedRunnerOp,
    HostingFact,
    RunnerAdmission,
)
from winter_fleet.runner.hosting.names import RecordedName
from winter_fleet.runner.hosting.ports import AdmittedRunner, HostKeyUnusable
from winter_fleet.runner.hosting.service import (
    HostedRunnerService,
    HostRunnerHubRefused,
    NewRunner,
    RunnerSettingsInvalid,
)
from winter_fleet.runner.hub.client import HostRefusalReason, HostRefused, IssuedIdentity, RetiredHostRunner
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.transactions import (
    LockedRunnerTransaction,
    RunnerLockKey,
    RunnerReadTransaction,
    RunnerTransaction,
    hosting_lock,
    runner_lock,
)

_AT = datetime(2026, 11, 19, tzinfo=UTC)
_SEALED = SealedValue(key_id="k1", nonce=b"n", ciphertext=b"c")


class _Hosted:
    def __init__(self, **facts: list[HostedRunnerOp]) -> None:
        self.held = {
            runner_id: [HostedRunnerFact(runner_id, _AT, op, OPERATOR, "api") for op in ops]
            for runner_id, ops in facts.items()
        }

    def hosted_runner_ids(self) -> frozenset[str]:
        return frozenset(self.held)

    def active(self) -> tuple[str, ...]:
        return tuple(r for r, facts in self.held.items() if all(f.op is HostedRunnerOp.ADDED for f in facts))

    def retired(self, *, transaction: RunnerReadTransaction | None = None) -> frozenset[str]:
        return frozenset(self.held) - set(self.active())

    def roster(self) -> HostedRoster:
        return HostedRoster(active=self.active(), retired=self.retired())

    def facts(self, runner_id: str) -> tuple[HostedRunnerFact, ...]:
        return tuple(self.held.get(runner_id, ()))

    def all_hosted(self) -> tuple[HostedRunner, ...]:
        return tuple(HostedRunner(runner_id, tuple(facts)) for runner_id, facts in self.held.items() if facts)

    def host(
        self,
        runner_ids: Sequence[str],
        hosting: HostingFact,
        *,
        alongside: Sequence[str],
        transaction: LockedRunnerTransaction,
    ) -> tuple[str, ...]:
        hosted = tuple(runner_id for runner_id in runner_ids if runner_id not in self.held)
        for runner_id in hosted:
            self.held[runner_id] = [HostedRunnerFact(runner_id, hosting.at, HostedRunnerOp.ADDED, OPERATOR, "api")]
        return hosted

    def append_fact(
        self, runner_id: str, op: HostedRunnerOp, hosting: HostingFact, *, transaction: LockedRunnerTransaction
    ) -> None:
        self.held[runner_id].append(HostedRunnerFact(runner_id, hosting.at, op, hosting.actor, hosting.door))

    def record_retired(self, runner_id: str, hosting: HostingFact, *, transaction: LockedRunnerTransaction) -> bool:
        raise NotImplementedError

    def drop(self, runner_id: str) -> bool:
        raise NotImplementedError


class _Unit:
    """A unit of work that records the locks it declares."""

    def __init__(self, declared: list[tuple[RunnerLockKey, ...]]) -> None:
        self._declared = declared

    def lock_set(self, *, keys: Sequence[RunnerLockKey] = (), leases: Sequence[str] = ()) -> _Unit:
        self._declared.append(tuple(keys))
        return self

    @property
    def locked(self) -> bool:
        return True


class _Transactions:
    def __init__(self) -> None:
        self.declared: list[tuple[RunnerLockKey, ...]] = []

    @contextmanager
    def begin(self) -> Generator[_Unit, None, None]:
        yield _Unit(self.declared)


class _Admissions:
    """The admitted runner's repositories and the host's hub tokens, recording each admission and its token; the
    runner's hosting is ``_Hosted``'s, so a later add sees the admitted runner's name taken."""

    def __init__(self) -> None:
        self.admitted: list[tuple[RunnerAdmission, SealedValue]] = []
        self.identities: list[RunnerIdentity] = []

    def of(self, runner_id: str) -> AdmittedRunner:
        return AdmittedRunner(identity=self, settings=self)

    def record_runner_identity(self, identity: RunnerIdentity, *, transaction: RunnerTransaction | None = None) -> None:
        self.identities.append(identity)

    def create_admitted(self, admission: RunnerAdmission, *, transaction: LockedRunnerTransaction) -> int:
        self.admitted.append((admission, _SEALED))
        _NAMED[admission.identity.runner_id] = admission.identity.runner_name
        return 1

    def seal_if_absent(
        self, runner_id: str, sealed: SealedValue, *, at: datetime, transaction: RunnerTransaction | None = None
    ) -> bool:
        admission, _ = self.admitted[-1]
        self.admitted[-1] = (admission, sealed)
        return True

    def named_runners(self, *, transaction: RunnerReadTransaction | None = None) -> tuple[str, ...]:
        return ()

    def recorded_names(self) -> dict[str, RecordedName]:
        return {}


class _Settings:
    def __init__(self, problems: Mapping[str, str] | None = None) -> None:
        self._problems = problems or {}

    def problems(self, name: str, entries: Mapping[str, Entry]) -> Mapping[str, str]:
        return self._problems


_NAMED: dict[str, str] = {}


class _Names:
    def names_of(self, runner_ids: Sequence[str]) -> Mapping[str, str]:
        named = {"rn_day": "day-1", **_NAMED}
        return {runner_id: named.get(runner_id, runner_id) for runner_id in runner_ids}

    def declared_names(self) -> frozenset[str]:
        return frozenset({"scaffold"})


class _Sealer:
    def __init__(self, unusable: str | None = None) -> None:
        self.unusable = unusable

    def ready(self) -> _Sealer:
        if self.unusable is not None:
            raise HostKeyUnusable(self.unusable)
        return self

    def seal_first(self, runner_id: str, token: str) -> SealedValue:
        return _SEALED


class _Hub:
    def __init__(self, refused: HostRefused | None = None) -> None:
        self.refused = refused
        self.calls: list[str] = []

    def add_runner(self, name: str, *, projects: tuple[str, ...] | None = None) -> IssuedIdentity | HostRefused:
        self.calls.append(f"add {name}")
        return self.refused or IssuedIdentity(runner_id="rn_new", runner_name=name, token="tok")

    def retire_runner(self, runner_id: str, *, force: bool = False) -> RetiredHostRunner | HostRefused:
        self.calls.append(f"retire {runner_id}")
        return self.refused or RetiredHostRunner(runner_id=runner_id, released_chunk_ids=("ch_1",))


def _service(
    hosted: _Hosted,
    hub: _Hub,
    admissions: _Admissions | None = None,
    settings: _Settings | None = None,
    sealer: _Sealer | None = None,
    transactions: _Transactions | None = None,
) -> HostedRunnerService:
    admissions = admissions or _Admissions()
    return HostedRunnerService(
        hosted=hosted,
        admitted=admissions,
        stored_names=admissions,
        hub_tokens=admissions,
        transactions=transactions or _Transactions(),
        settings=settings or _Settings(),
        names=_Names(),
        tokens=sealer or _Sealer(),
        hub=hub,
        clock=FixedClock(_AT),
    )


def _new(name: str = "night-1") -> NewRunner:
    return NewRunner(name=name, projects=("default",), entries={"agents": Entry(1)})


def _held(service: HostedRunnerService, runner_id: str) -> HostedRunner:
    held = service.held(runner_id)
    assert held is not None
    return held


def test_a_new_runner_binds_a_project_naming_no_workspace_to_the_hosts_only_one() -> None:
    new = NewRunner.of("night-1", [("p1", None), ("p2", "ws-b")], {"agents": 2}, workspaces=["ws-a"])

    assert new.projects == ("p1", "p2")
    assert new.entries == {
        "agents": Entry(2),
        "projects": Entry([{"project": "p1", "workspace": "ws-a"}, {"project": "p2", "workspace": "ws-b"}]),
    }


def test_a_new_runner_on_a_host_of_several_workspaces_leaves_an_unnamed_one_unbound() -> None:
    new = NewRunner.of("night-1", [("p1", None)], {}, workspaces=["ws-a", "ws-b"])

    assert new.entries == {"projects": Entry([{"project": "p1"}])}


def test_two_adds_of_one_name_at_once_admit_only_one() -> None:
    entered, release = threading.Event(), threading.Event()

    class _SlowHub(_Hub):
        def add_runner(self, name: str, *, projects: tuple[str, ...] | None = None) -> IssuedIdentity | HostRefused:
            entered.set()
            release.wait(5)
            return super().add_runner(name, projects=projects)

    hosted = _Hosted()
    admissions = _Admissions()
    service = _service(hosted, _SlowHub(), admissions)
    refused: list[RunnerSettingsInvalid] = []

    def add() -> None:
        try:
            service.add(_new("dup"), actor="alice", door=API)
        except RunnerSettingsInvalid as exc:
            refused.append(exc)

    first = threading.Thread(target=add)
    first.start()
    assert entered.wait(5)
    second = threading.Thread(target=add)
    second.start()
    second.join(0.2)
    release.set()
    first.join(5)
    second.join(5)

    assert len(admissions.admitted) == 1
    assert len(refused) == 1
    _NAMED.clear()


def test_an_add_mints_at_the_hub_then_admits_the_runner_whole() -> None:
    hub, admissions, transactions = _Hub(), _Admissions(), _Transactions()
    hosted = _Hosted(rn_day=[HostedRunnerOp.ADDED])

    added = _service(hosted, hub, admissions, transactions=transactions).add(_new(), actor="alice", door=API)

    assert (added.runner_id, added.name) == ("rn_new", "night-1")
    assert hub.calls == ["add night-1"]
    ((admission, token),) = admissions.admitted
    assert (admission.identity.runner_id, admission.actor, admission.door, admission.at) == (
        "rn_new",
        "alice",
        API,
        _AT,
    )
    assert admission.entries == {"agents": Entry(1), "name": Entry("night-1")}
    assert token == _SEALED
    assert [identity.runner_id for identity in admissions.identities] == ["rn_new"]
    assert "rn_new" in hosted.active()
    assert transactions.declared == [(hosting_lock(), runner_lock("rn_new"))]


@pytest.mark.parametrize("name", ["day-1", "scaffold"])
def test_an_add_under_a_name_the_host_holds_is_refused_before_the_hub(name: str) -> None:
    hub = _Hub()
    with pytest.raises(RunnerSettingsInvalid) as refused:
        _service(_Hosted(rn_day=[HostedRunnerOp.ADDED]), hub).add(_new(name), actor="alice", door=API)
    assert "name" in refused.value.problems
    assert hub.calls == []


def test_a_retired_runners_name_is_free_again() -> None:
    hosted = _Hosted(rn_day=[HostedRunnerOp.ADDED, HostedRunnerOp.RETIRED])
    assert _service(hosted, _Hub()).add(_new("day-1"), actor="alice", door=API).name == "day-1"


def test_an_add_whose_settings_would_not_resolve_names_every_key_and_asks_nothing() -> None:
    hub, admissions = _Hub(), _Admissions()
    with pytest.raises(RunnerSettingsInvalid) as refused:
        _service(_Hosted(), hub, admissions, _Settings({"agents": "must be a positive integer"})).add(
            _new("day-1"), actor="alice", door=API
        )
    assert refused.value.problems == {"agents": "must be a positive integer"}
    assert (hub.calls, admissions.admitted) == ([], [])


def test_an_add_whose_host_key_cannot_seal_asks_the_hub_nothing_and_admits_nothing() -> None:
    hub, admissions = _Hub(), _Admissions()
    with pytest.raises(HostKeyUnusable):
        _service(_Hosted(), hub, admissions, sealer=_Sealer("bad key")).add(_new(), actor="alice", door=API)
    assert (hub.calls, admissions.admitted) == ([], [])


def test_settings_are_refused_ahead_of_an_unusable_host_key() -> None:
    settings = _Settings({"agents": "must be a positive integer"})
    with pytest.raises(RunnerSettingsInvalid):
        _service(_Hosted(), _Hub(), settings=settings, sealer=_Sealer("bad key")).add(_new(), actor="alice", door=API)


def test_the_hubs_refusal_of_the_host_admits_nothing() -> None:
    admissions = _Admissions()
    refused = HostRefused(HostRefusalReason.CREDENTIAL_REFUSED, 401, "unknown host token")
    with pytest.raises(HostRunnerHubRefused):
        _service(_Hosted(), _Hub(refused), admissions).add(_new(), actor="alice", door=API)
    assert admissions.admitted == []


def test_a_retire_asks_the_hub_then_records_the_fact() -> None:
    hosted, hub, transactions = _Hosted(rn_day=[HostedRunnerOp.ADDED]), _Hub(), _Transactions()

    service = _service(hosted, hub, transactions=transactions)
    retired = service.retire(_held(service, "rn_day"), force=True, actor="alice", door=API)

    assert (retired.name, retired.released_chunk_ids, retired.already) == ("day-1", ("ch_1",), False)
    assert hub.calls == ["retire rn_day"]
    assert transactions.declared == [(hosting_lock(),)]
    assert [(f.op, f.actor, f.door) for f in hosted.facts("rn_day")][-1] == (HostedRunnerOp.RETIRED, "alice", API)


def test_a_retired_runners_retire_asks_and_writes_nothing() -> None:
    hosted, hub = _Hosted(rn_day=[HostedRunnerOp.ADDED, HostedRunnerOp.RETIRED]), _Hub()

    service = _service(hosted, hub)
    retired = service.retire(_held(service, "rn_day"), force=False, actor="alice", door=API)

    assert retired.already
    assert hub.calls == []
    assert len(hosted.facts("rn_day")) == 2


def test_a_retire_finding_the_runner_retired_once_the_hub_answers_appends_no_second_fact() -> None:
    hosted = _Hosted(rn_day=[HostedRunnerOp.ADDED])
    service = _service(hosted, _Hub())
    held = _held(service, "rn_day")
    hosted.held["rn_day"].append(HostedRunnerFact("rn_day", _AT, HostedRunnerOp.RETIRED, "hub", "hub"))

    retired = service.retire(held, force=False, actor="alice", door=API)

    assert (retired.already, retired.released_chunk_ids) == (False, ("ch_1",))
    assert [f.op for f in hosted.facts("rn_day")] == [HostedRunnerOp.ADDED, HostedRunnerOp.RETIRED]


def test_a_runner_the_store_does_not_hold_is_not_held() -> None:
    assert _service(_Hosted(), _Hub()).held("rn_nobody") is None


def test_the_hubs_refusal_of_a_retire_records_nothing() -> None:
    hosted = _Hosted(rn_day=[HostedRunnerOp.ADDED])
    refused = HostRefused(HostRefusalReason.NOT_FOUND, 404, "runner rn_day is not under this host")
    service = _service(hosted, _Hub(refused))
    with pytest.raises(HostRunnerHubRefused):
        service.retire(_held(service, "rn_day"), force=False, actor="alice", door=API)
    assert len(hosted.facts("rn_day")) == 1
