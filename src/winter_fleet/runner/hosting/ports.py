"""The hosted-runner repository and admitted-runner seams, and the seams a host starts a runner through."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from winter_fleet.foundation.registry.scopes import OwnedChild
from winter_fleet.foundation.runner_start_step import RunnerStartStep
from winter_fleet.foundation.secrets.sealing import SealedValue
from winter_fleet.foundation.settings_record.vocabulary import Entry
from winter_fleet.runner.hosting.model import (
    HaltedRunner,
    HostedRoster,
    HostedRunner,
    HostedRunnerFact,
    HostedRunnerOp,
    HostingFact,
    RunnerAdmission,
    RunnerProcess,
    StartupNote,
)
from winter_fleet.runner.hosting.names import RecordedName
from winter_fleet.runner.hub.client import IHostRunnerAdder, IHostRunnerRetirer
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.transactions import LockedRunnerTransaction, RunnerReadTransaction, RunnerTransaction


class StartableRunner(Protocol):
    """A runner built and not yet started. ``id`` is its runner id, the one it is claimed and held under."""

    @property
    def id(self) -> str: ...


class IReadHostedRunnerRepository(Protocol):
    """Which runners the host holds, and the facts each one's state derives from."""

    def hosted_runner_ids(self) -> frozenset[str]:
        """Every runner with a hosted row, added or retired."""
        ...

    def roster(self) -> HostedRoster:
        """The active and the retired runners, both read from one snapshot."""
        ...

    def active(self) -> tuple[str, ...]:
        """The runners no fact retires, in the order they were first hosted."""
        ...

    def retired(self, *, transaction: RunnerReadTransaction | None = None) -> frozenset[str]:
        """The runners a ``retired`` fact names, read in ``transaction`` when given."""
        ...

    def facts(self, runner_id: str) -> tuple[HostedRunnerFact, ...]:
        """``runner_id``'s facts, oldest first; none for a runner the host never held."""
        ...

    def all_hosted(self) -> tuple[HostedRunner, ...]:
        """Every hosted runner holding a fact, in the order it was first hosted, each with its facts oldest first — the
        whole set in one read."""
        ...


class IReadRunnerNames(Protocol):
    """Which runners the store's identity rows name, and what it records of each one's name."""

    def named_runners(self, *, transaction: RunnerReadTransaction | None = None) -> tuple[str, ...]:
        """The ids of the runners the store's identity rows name, oldest first, read in ``transaction`` when
        given."""
        ...

    def recorded_names(self) -> dict[str, RecordedName]:
        """Each runner's recorded name, by id, read in one pass."""
        ...


class IWriteHostedRunnerRepository(IReadHostedRunnerRepository, Protocol):
    def host(
        self,
        runner_ids: Sequence[str],
        hosting: HostingFact,
        *,
        alongside: Sequence[str],
        transaction: LockedRunnerTransaction,
    ) -> tuple[str, ...]:
        """Give each of ``runner_ids`` the store does not already hold, added or retired, a hosted row and an
        ``added`` fact; the ones it hosted, in order. A store hosting no runner yet first hosts every runner
        ``alongside`` (the ones its identity rows already name) under the seed's door and actor. ``transaction``
        covers :func:`~winter_fleet.runner.transactions.hosting_lock`."""
        ...

    def append_fact(
        self, runner_id: str, op: HostedRunnerOp, hosting: HostingFact, *, transaction: LockedRunnerTransaction
    ) -> None:
        """Append one fact about a runner the store holds, in ``transaction``, which covers
        :func:`~winter_fleet.runner.transactions.hosting_lock`."""
        ...

    def record_retired(self, runner_id: str, hosting: HostingFact, *, transaction: LockedRunnerTransaction) -> bool:
        """Host ``runner_id`` unless the store holds it and append its ``retired`` fact, unless one is held — read in
        ``transaction``, which covers :func:`~winter_fleet.runner.transactions.hosting_lock`; whether it was
        recorded."""
        ...


class IWriteAdmittedIdentity(Protocol):
    """The admitted runner's identity row."""

    def record_runner_identity(self, identity: RunnerIdentity, *, transaction: RunnerTransaction | None = None) -> None:
        """Write ``identity`` as the bound runner's row, updated in place when one is held — in ``transaction`` when
        given, which covers the runner's :func:`~winter_fleet.runner.transactions.runner_lock`."""
        ...


class IWriteAdmittedSettings(Protocol):
    """The admitted runner's first settings revision."""

    def create_admitted(self, admission: RunnerAdmission, *, transaction: LockedRunnerTransaction) -> int:
        """Write ``admission``'s entries as the next revision with the ``create`` change naming them, in
        ``transaction``, which covers the runner's :func:`~winter_fleet.runner.transactions.runner_lock`; the
        revision."""
        ...


class IWriteAdmittedHubToken(Protocol):
    """A runner's first sealed hub token."""

    def seal_if_absent(
        self, runner_id: str, sealed: SealedValue, *, at: datetime, transaction: LockedRunnerTransaction | None = None
    ) -> bool:
        """Insert ``sealed`` as the runner's first row unless one is held, in ``transaction`` when given; whether it
        was inserted."""
        ...


@dataclass(frozen=True)
class AdmittedRunner:
    """The identity and settings repositories bound to one admitted runner."""

    identity: IWriteAdmittedIdentity
    settings: IWriteAdmittedSettings


class IAdmittedRunners(Protocol):
    """The repositories of whichever runner the hub mints or joins, bound to it."""

    def of(self, runner_id: str) -> AdmittedRunner: ...


class INewRunnerSettings(Protocol):
    """A new runner's settings, judged as a write of them is before anything is minted."""

    def problems(self, name: str, entries: Mapping[str, Entry]) -> Mapping[str, str]:
        """Every failing key of ``entries`` (its ``name`` among them) and why; empty when they would resolve."""
        ...


class IHostedRunnerNames(Protocol):
    """The names the host's runners go by."""

    def names_of(self, runner_ids: Sequence[str]) -> Mapping[str, str]:
        """Each of ``runner_ids``' names, read for all of them at once: its ``[[runner]]``'s, else its stored ``name``
        entry, else its identity row's, else its id."""
        ...

    def declared_names(self) -> frozenset[str]:
        """Every ``[[runner]]`` entry's name — one standing for an active runner, a scaffold not yet joined, or one
        retired — each held by the host file, so no added runner may take it."""
        ...


class HostKeyUnusable(Exception):
    """The host's key cannot seal a token. ``reason`` says why and never holds key material."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class IRunnerTokenSealer(Protocol):
    def seal_first(self, runner_id: str, token: str) -> SealedValue:
        """``token`` sealed as ``runner_id``'s first row."""
        ...


class IHostSealingKey(Protocol):
    def ready(self) -> IRunnerTokenSealer:
        """The sealer, its key resolved now; :class:`HostKeyUnusable` when the host's key cannot seal."""
        ...


class IHostRunnerHub(IHostRunnerAdder, IHostRunnerRetirer, Protocol):
    """The host's hub calls that add and retire its runners."""


class IRunnerResume(Protocol):
    """One runner's restart-resume hooks, over its own store."""

    def on_startup(self) -> int: ...
    def recover_takeovers(self) -> int: ...
    def reconcile_sessions(self) -> int: ...
    def on_shutdown(self) -> int: ...


class IWiredRunner(Protocol):
    """One runner's served routes and stepper, as the app wired them."""

    def quiesce(self) -> None:
        """Wait out the runner's in-flight pass."""
        ...

    def close(self) -> None:
        """Close its stepper and the hub clients its routes own."""
        ...


class IRunnerDrivers(Protocol):
    """One runner's timed drivers — none on a ``stepped`` host."""

    def start(self) -> None: ...
    def stop(self) -> None: ...


class IRunnerStart[W: IWiredRunner, R: IRunnerResume](Protocol):
    """One runner's start and removal, step by step: its resume hooks, startup checks, scratch reconcile and notes, and
    its wiring, serving, halting, withdrawal and drivers."""

    def resume(self, runner: RunnerProcess, child: OwnedChild | None) -> R:
        """``runner``'s restart-resume hooks, resolved from ``child``."""
        ...

    def check_worker_shell(self, runner: RunnerProcess, child: OwnedChild | None) -> None:
        """Refuse to start ``runner`` when the shell its workers run under is missing or not executable."""
        ...

    def announce_rejected_tracing(self, runner: RunnerProcess, child: OwnedChild | None) -> None:
        """Announce any tracing settings of ``runner``'s that were rejected."""
        ...

    def reconcile_scratch(self, runner_id: str) -> None:
        """Reconcile ``runner_id``'s worker scratch before it can spawn."""
        ...

    def announce(self, note: StartupNote) -> None:
        """Tell the operator what a startup step did."""
        ...

    def wire(self, runner: RunnerProcess, child: OwnedChild | None) -> W:
        """Wire ``runner``'s routes and its stepper, resolved from ``child``, not yet served."""
        ...

    def serve(self, runner: RunnerProcess, wired: W) -> None:
        """Serve ``wired`` in the app's registry."""
        ...

    def withdraw(self, runner_id: str) -> None:
        """Stop serving ``runner_id``, which then answers ``404``."""
        ...

    def halt(self, runner: HaltedRunner) -> None:
        """Hold ``runner`` halted in the app's registry, its routes answering ``503`` with its reasons."""
        ...

    def drive(self, runner: RunnerProcess, wired: W) -> IRunnerDrivers:
        """Start ``runner``'s drivers; none on a ``stepped`` host."""
        ...


class IRunnerChildren[B: StartableRunner](Protocol):
    """Opens runner children and builds what each holds. Whoever opens one tracks and closes it."""

    def open(self, built: B) -> OwnedChild:
        """A new child for ``built``, owned by its runner id, with nothing of it built yet."""
        ...

    def build_eager(self, child: OwnedChild, composed: Callable[[RunnerProcess], None]) -> None:
        """Build ``child``'s eager types in order, handing ``composed`` its runner as soon as it is composed."""
        ...

    def compose(self, child: OwnedChild) -> RunnerProcess:
        """The runner ``child`` composes."""
        ...


class RunnerStartFailed(Exception):
    """A runner's start failed at ``step``; nothing of it is served."""

    def __init__(self, runner_id: str, step: RunnerStartStep, error: str) -> None:
        super().__init__(f"runner {runner_id}: {step}: {error}")
        self.runner_id = runner_id
        self.step: RunnerStartStep = step
        self.error = error


class IHostedRunnerSource[B: StartableRunner](Protocol):
    """What starts a runner the store hosts: its seeded projection, read at the tick that starts it."""

    def built(self, runner_id: str) -> B | HaltedRunner: ...
