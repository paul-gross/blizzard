"""The hosted-runner repository and admission seams, and the seams a host starts a runner through."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Protocol

from blizzard.foundation.registry.scopes import OwnedChild
from blizzard.foundation.runner_start_step import RunnerStartStep
from blizzard.foundation.secrets.sealing import SealedValue
from blizzard.foundation.settings_record.vocabulary import Entry
from blizzard.runner.hosting.model import (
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
from blizzard.runner.hosting.names import RecordedName
from blizzard.runner.hub.client import IHostRunnerAdder, IHostRunnerRetirer
from blizzard.runner.hub.identity import RunnerIdentity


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

    def retired(self) -> frozenset[str]:
        """The runners a ``retired`` fact names."""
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

    def named_runners(self) -> tuple[str, ...]:
        """The ids of the runners the store's identity rows name, oldest first."""
        ...

    def recorded_names(self) -> dict[str, RecordedName]:
        """Each runner's recorded name, by id, read in one pass."""
        ...


class IWriteHostedRunnerRepository(IReadHostedRunnerRepository, Protocol):
    def host(self, runner_ids: Sequence[str], hosting: HostingFact) -> tuple[str, ...]:
        """Give each of ``runner_ids`` the store does not already hold, added or retired, a hosted row and an
        ``added`` fact, all in one transaction; the ones it hosted, in order."""
        ...

    def append_fact(self, runner_id: str, op: HostedRunnerOp, hosting: HostingFact) -> None:
        """Append one fact about a runner the store holds."""
        ...

    def record_retired(self, runner_id: str, hosting: HostingFact) -> bool:
        """In one transaction, host ``runner_id`` unless the store holds it and append its ``retired`` fact, unless
        one is held; whether it was recorded."""
        ...


class IAdmissionHandle(Protocol):
    """One open admission — the write transaction its runner and host halves share. The domain-facing view declares
    no connection access; each store's own ``*_locked`` method recovers what it runs on."""

    @property
    def runner_id(self) -> str:
        """The runner admitted."""
        ...


class IWriteAdmittedIdentity(Protocol):
    """The runner half of an admission: the admitted runner's identity row, on the admission's own transaction."""

    def record_admitted_locked(self, handle: IAdmissionHandle, identity: RunnerIdentity) -> None:
        """Write ``identity`` as the admitted runner's row, updated in place when one is held."""
        ...


class IWriteAdmittedSettings(Protocol):
    """The admitted runner's first settings revision, on the admission's own transaction."""

    def create_admitted_locked(self, handle: IAdmissionHandle, admission: RunnerAdmission) -> int:
        """Write ``admission``'s entries as the next revision with the ``create`` change naming them; the revision."""
        ...


class IWriteAdmittedHosting(Protocol):
    """The host half of an admission: the admitted runner's hosting, on the admission's own transaction."""

    def host_admitted_locked(self, handle: IAdmissionHandle, hosting: HostingFact, *, alongside: Sequence[str]) -> bool:
        """Host the admitted runner unless the store already holds it; whether it was hosted. A store hosting no
        runner yet first hosts every runner ``alongside`` (the ones its identity rows already name), under the seed's
        door and actor."""
        ...


class IWriteAdmittedHubToken(Protocol):
    """The admitted runner's sealed hub token, on the admission's own transaction."""

    def seal_admitted_locked(self, handle: IAdmissionHandle, sealed: SealedValue, *, at: datetime) -> bool:
        """Insert ``sealed`` as the admitted runner's first row unless one is held; whether it was inserted."""
        ...


class IRunnerAdmission(Protocol):
    """One runner's identity row and its hosting written in one transaction, so no crash leaves the row unhosted.
    Bound to that one runner."""

    def admit(self, admission: RunnerAdmission, token: SealedValue) -> None:
        """Write an added runner's identity row, first settings revision, hosted row, ``added`` fact and sealed
        token (inserted only where none is held)."""
        ...

    def record_joined(self, identity: RunnerIdentity, hosting: HostingFact, token: SealedValue | None = None) -> None:
        """Write a joined runner's identity row and, unless the store already holds it, its hosted row and ``added``
        fact, with ``token`` as its sealed hub token's first row unless it holds one, in one transaction."""
        ...


class IRunnerAdmissions(Protocol):
    """An admission bound to each runner the hub mints."""

    def admission(self, runner_id: str) -> IRunnerAdmission: ...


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
