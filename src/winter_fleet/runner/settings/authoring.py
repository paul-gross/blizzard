"""Runner and host settings edits, independent of the calling transport."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.config_keys import ConfigRegistry
from winter_fleet.foundation.host_record_kind import HOST_RECORD_KIND, RUNNER_RECORD_KIND, RecordKind
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.settings_record.refusals import SettingsInvalid
from winter_fleet.foundation.settings_record.validator import Validate
from winter_fleet.foundation.settings_record.vocabulary import Change, Door, Entry, FieldChange
from winter_fleet.runner.host_records.model import RecordActor, RecordFactOp
from winter_fleet.runner.host_records.ports import (
    IWriteHostRecordRepository,
    IWriteHostSubscriptionRecords,
    IWriteHostWorkspaceRecords,
)
from winter_fleet.runner.marks.images import MarkImages
from winter_fleet.runner.settings.apply import (
    ApplyInvalid,
    HeldHostState,
    HeldRunner,
    HostSettingsPlan,
    export_host_settings,
    plan_host_settings,
    runner_unknown,
    stated_runners,
)
from winter_fleet.runner.settings.policy import check_host_keys, check_keys
from winter_fleet.runner.settings.ports import (
    IHeldSettingsRecords,
    IJudgeHostApply,
    IWakeDrivers,
    IWriteHostSettings,
    IWriteRunnerSettings,
    PreparedApply,
)
from winter_fleet.runner.transactions import (
    IHostTransactions,
    IRunnerReadUnits,
    IRunnerTransactions,
    RunnerReadTransaction,
    host_records_lock,
    host_settings_lock,
    runner_lock,
)

_log = get_logger("winter_fleet.runner.settings")


class SettingsAuthoringReader(Protocol):
    def validate(self, entries: Mapping[str, Entry]) -> Mapping[str, str]: ...


def image_judged(validate: Validate, problems: Mapping[str, str]) -> Validate:
    """``validate`` beside ``problems`` with the image file the write sets, which the entries' own parse never reads."""

    def judged(entries: Mapping[str, Entry]) -> Mapping[str, str]:
        return {**problems, **validate(entries)}

    return judged


class RunnerSettingsAuthoring:
    def __init__(
        self,
        reader: SettingsAuthoringReader,
        store: IWriteRunnerSettings,
        registry: ConfigRegistry,
        transactions: IRunnerTransactions,
        runner_id: str,
        images: MarkImages,
    ) -> None:
        self._reader = reader
        self._store = store
        self._registry = registry
        self._transactions = transactions
        self._runner_id = runner_id
        self._images = images

    def edit(
        self, sets: Mapping[str, object], unsets: frozenset[str], *, if_match: int | None, door: Door, actor: str
    ) -> None:
        both = sets.keys() & unsets
        if both:
            raise SettingsInvalid(dict.fromkeys(sorted(both), "cannot both set and unset"))
        check_keys(self._registry, [*sets, *unsets])
        validate = image_judged(self._reader.validate, self._images.problems(sets))
        with self._transactions.begin() as unit:
            self._store.write(
                Change("edit", sets=sets, unsets=unsets),
                if_match=if_match,
                validate=validate,
                door=door,
                actor=actor,
                transaction=unit.lock_set(keys=[runner_lock(self._runner_id)]),
            )


class HostSettingsValidator(Protocol):
    def validate(self, entries: Mapping[str, Entry]) -> Mapping[str, str]: ...


#: The host keys a timed driver's wait is counted in; a write moving one wakes every driver to re-read it.
INTERVAL_KEYS = frozenset({"tick_seconds", "tracing.sweep_seconds"})


class HostSettingsAuthoring:
    """The host record's one write path: every door's edit is refused or committed here. A committed write that
    moves an interval key wakes ``drivers``, after its commit."""

    def __init__(
        self,
        reader: HostSettingsValidator,
        store: IWriteHostSettings,
        registry: ConfigRegistry,
        transactions: IRunnerTransactions,
        images: MarkImages,
        *,
        drivers: IWakeDrivers | None = None,
    ) -> None:
        self._reader = reader
        self._store = store
        self._registry = registry
        self._transactions = transactions
        self._images = images
        self._drivers = drivers

    def edit(
        self, sets: Mapping[str, object], unsets: frozenset[str], *, if_match: int | None, door: Door, actor: str
    ) -> tuple[FieldChange, ...]:
        both = sets.keys() & unsets
        if both:
            raise SettingsInvalid(dict.fromkeys(sorted(both), "cannot both set and unset"))
        check_host_keys(self._registry, [*sets, *unsets])
        validate = image_judged(self._reader.validate, self._images.problems(sets))
        with self._transactions.begin() as unit:
            moved = self._store.write(
                Change("edit", sets=sets, unsets=unsets),
                if_match=if_match,
                validate=validate,
                door=door,
                actor=actor,
                transaction=unit.lock_set(keys=[host_settings_lock()]),
            )
        if self._drivers is not None and any(change.key in INTERVAL_KEYS for change in moved):
            self._drivers.wake()
        return moved


def build_host_settings_authoring(
    reader: HostSettingsValidator,
    store: IWriteHostSettings,
    registry: ConfigRegistry,
    transactions: IHostTransactions,
    images: MarkImages,
    drivers: IWakeDrivers,
) -> HostSettingsAuthoring:
    """The host record's write path over ``store``, judged by ``reader``, waking ``drivers`` after an interval moves."""
    return HostSettingsAuthoring(reader, store, registry, transactions, images, drivers=drivers)


class _DryRun(Exception):
    """Rolls a dry run's unit back once every write ran."""

    def __init__(self, plan: HostSettingsPlan) -> None:
        super().__init__("dry run")
        self.plan = plan


#: The door every row an apply writes carries; set here, never read from a request.
_APPLY_DOOR: Door = "apply"


@dataclass(frozen=True)
class HostSettingsRecords:
    """The records a host settings document states: the host's own, its workspaces and subscriptions, and each
    runner the host serves now, by id."""

    host: IWriteHostSettings
    workspaces: IWriteHostWorkspaceRecords
    subscriptions: IWriteHostSubscriptionRecords
    runners: IHeldSettingsRecords


class HostSettingsApplication:
    """The host settings document's apply and export. An apply plans the document against the state its unit reads
    under its locks, judges every write beside the state the whole document leaves, and writes it in one
    unit — or, on a dry run, writes it and rolls it back. A committed apply that moves an interval key wakes
    ``drivers``, after its commit."""

    def __init__(
        self,
        records: HostSettingsRecords,
        transactions: IHostTransactions,
        reads: IRunnerReadUnits,
        judge: IJudgeHostApply,
        registry: ConfigRegistry,
        clock: IClock,
        images: MarkImages,
        *,
        drivers: IWakeDrivers | None = None,
    ) -> None:
        self._records = records
        self._transactions = transactions
        self._reads = reads
        self._judge = judge
        self._registry = registry
        self._clock = clock
        self._images = images
        self._drivers = drivers

    def apply(
        self, document: Mapping[str, object], *, actor: str, dry_run: bool
    ) -> tuple[str | None, HostSettingsPlan]:
        """The apply's id — ``None`` on a dry run, or when the document writes nothing, since no change row carries it —
        and its plan. Raises :class:`ApplyRefusal` or
        :class:`ApplyInvalid`, writing nothing."""
        apply_id = None if dry_run else Id.mint(IdPrefix.CONFIG_APPLY, self._clock).value
        by = RecordActor(actor=actor, door=_APPLY_DOOR, at=self._clock.now(), apply_id=apply_id)
        try:
            plan = self._write(document, by, dry_run=dry_run)
        except _DryRun as preview:
            plan = preview.plan
        else:
            _log.info("host settings applied", apply_id=apply_id, actor=actor, writes=plan.writes())
        moved = {
            outcome.key for outcome in plan.outcomes if outcome.kind == HOST_RECORD_KIND and outcome.op != "unchanged"
        }
        if not dry_run and self._drivers is not None and moved & INTERVAL_KEYS:
            self._drivers.wake()
        return (apply_id if plan.writes() else None), plan

    def export(self) -> dict[str, object]:
        """The document stating every entry not at its default, which applies back moving nothing."""
        runners = self._records.runners.records()
        with self._reads.read() as transaction:
            held = self._held(transaction, sorted(runners.items()))
        return export_host_settings(held.host, held.runners, held.workspaces, held.subscriptions)

    def _write(self, document: Mapping[str, object], by: RecordActor, *, dry_run: bool) -> HostSettingsPlan:
        """Take every lock — the host record, then its workspace and subscription records, then each stated runner the
        host holds — read the held state under them, plan and judge the apply against it, then make its writes. Rolled
        back whole on any refusal, and on ``dry_run`` by :class:`_DryRun` after every write ran."""
        hosted = self._records.runners.records()
        stated = {
            runner_id: hosted[runner_id] for runner_id in sorted(set(stated_runners(document))) if runner_id in hosted
        }
        with self._transactions.begin() as unit:
            locked = unit.lock_set(
                keys=[
                    host_settings_lock(),
                    host_records_lock(RecordKind.WORKSPACE),
                    host_records_lock(RecordKind.SUBSCRIPTION),
                    *(runner_lock(runner_id) for runner_id in stated),
                ]
            )
            prepared = self._prepare(document, self._held(locked, stated.items()))
            plan = prepared.plan
            if plan.host is not None:
                try:
                    self._records.host.write(
                        plan.host,
                        if_match=plan.host_if_match,
                        validate=prepared.validate_host,
                        door=by.door,
                        actor=by.actor,
                        apply_id=by.apply_id,
                        transaction=locked,
                    )
                except SettingsInvalid as exc:
                    raise ApplyInvalid(exc.errors, record_kind=HOST_RECORD_KIND) from exc
            for write in plan.records:
                self._kind(write.record.kind).apply(write, by, transaction=locked)
            for runner in plan.runners:
                try:
                    stated[runner.runner_id].write(
                        runner.change,
                        if_match=runner.if_match,
                        validate=prepared.validate_runner[runner.runner_id],
                        door=by.door,
                        actor=by.actor,
                        apply_id=by.apply_id,
                        transaction=locked,
                    )
                except SettingsInvalid as exc:
                    raise ApplyInvalid(exc.errors, record_kind=RUNNER_RECORD_KIND, record_key=runner.runner_id) from exc
            if dry_run:
                raise _DryRun(plan)
        return plan

    def _held(
        self, transaction: RunnerReadTransaction, runners: Iterable[tuple[str, IWriteRunnerSettings]]
    ) -> HeldHostState:
        """The host record, ``runners``' records and every workspace and subscription record, retired ones included,
        as ``transaction`` reads them."""
        return HeldHostState(
            host=self._records.host.snapshot(transaction=transaction),
            runners=tuple(
                HeldRunner(runner_id, record.snapshot(transaction=transaction)) for runner_id, record in runners
            ),
            workspaces=self._records.workspaces.records(retired=True, transaction=transaction),
            subscriptions=self._records.subscriptions.records(retired=True, transaction=transaction),
        )

    def _kind(self, kind: RecordKind) -> IWriteHostRecordRepository:
        return self._records.workspaces if kind is RecordKind.WORKSPACE else self._records.subscriptions

    def _prepare(self, document: Mapping[str, object], state: HeldHostState) -> PreparedApply:
        plan = plan_host_settings(document, state, self._registry)
        for write in plan.records:
            if write.fact is RecordFactOp.RETIRED:
                continue
            problems = self._judge.record(write.record.kind, write.record, plan.entries, plan.records_after)
            if problems:
                raise ApplyInvalid(problems, record_kind=write.record.kind, record_key=write.record.key)

        def validate_host(entries: Mapping[str, Entry]) -> Mapping[str, str]:
            return self._judge.host(entries, plan.records_after)

        def validate_runner(runner_id: str) -> Validate:
            def validate(entries: Mapping[str, Entry]) -> Mapping[str, str]:
                problems = self._judge.runner(runner_id, entries, host_entries=plan.entries, records=plan.records_after)
                if problems is None:
                    # Withdrawn since the apply read the served set: refused as the same document would be now.
                    raise runner_unknown(runner_id)
                return problems

            return validate

        return PreparedApply(
            plan,
            validate_host=image_judged(
                validate_host, self._images.problems(plan.host.sets) if plan.host is not None else {}
            ),
            validate_runner={
                write.runner_id: image_judged(
                    validate_runner(write.runner_id), self._images.problems(write.change.sets)
                )
                for write in plan.runners
            },
        )
