"""The host's runner lifecycle: the roster and live set of its runners, each one's start and drain, the host tick's
decision over its hosted runners — which to start and which to drain — and the start failures it retries."""

from __future__ import annotations

import contextlib
import functools
import threading
import weakref
from collections.abc import Callable, Collection, Generator, Sequence
from dataclasses import dataclass, field
from typing import Any

from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.registry.scopes import OwnedChild
from winter_fleet.foundation.roles import collaborator, domain_model
from winter_fleet.foundation.runner_start_step import RunnerStartStep
from winter_fleet.runner.hosting.model import HaltedRunner, RunnerProcess, StartupNote
from winter_fleet.runner.hosting.ports import (
    IHostedRunnerSource,
    IReadHostedRunnerRepository,
    IRunnerChildren,
    IRunnerDrivers,
    IRunnerResume,
    IRunnerStart,
    IWiredRunner,
    RunnerStartFailed,
    StartableRunner,
)
from winter_fleet.runner.hub.sealed_tokens import IWriteHubTokenRepository


@domain_model
@dataclass(frozen=True)
class ReconcilePlan:
    """What one reconcile does: the runners to start, in hosting order, the running ones to drain, and the held start
    failures of runners no longer to start, which are dropped."""

    start: tuple[str, ...] = ()
    drain: tuple[str, ...] = ()
    forget_failures: tuple[str, ...] = ()

    def empty(self) -> bool:
        return not (self.start or self.drain or self.forget_failures)


def reconcile(
    active: Sequence[str], retired: Collection[str], running: Collection[str], failed: Collection[str]
) -> ReconcilePlan:
    """Start every ``active`` runner not ``running`` — a ``failed`` start among them, so it is retried — and drain every
    ``retired`` one still ``running``. A runner both active and retired is retired: retirement is final."""
    start = tuple(runner_id for runner_id in active if runner_id not in running and runner_id not in retired)
    drain = tuple(sorted(runner_id for runner_id in running if runner_id in retired))
    forget = tuple(sorted(runner_id for runner_id in failed if runner_id not in start))
    return ReconcilePlan(start=start, drain=drain, forget_failures=forget)


@domain_model
@dataclass(frozen=True)
class RunnerStartFailure:
    """Why one runner's latest start failed: the step it stopped at and the error."""

    step: RunnerStartStep
    error: str


class RunnerStartFailures:
    """Each runner whose latest start failed, by id, until it starts or is no longer to start."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: dict[str, RunnerStartFailure] = {}

    def hold(self, runner_id: str, failure: RunnerStartFailure) -> bool:
        """Hold ``failure`` as ``runner_id``'s; whether it differs from the one held."""
        with self._lock:
            changed = self._held.get(runner_id) != failure
            self._held[runner_id] = failure
            return changed

    def clear(self, runner_id: str) -> None:
        with self._lock:
            self._held.pop(runner_id, None)

    def of(self, runner_id: str) -> RunnerStartFailure | None:
        with self._lock:
            return self._held.get(runner_id)

    def failed(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._held)


class HostRunnerRoster:
    """The runners a host currently holds, their claims, and the runners it holds halted, read by host-scoped passes
    and the host's readiness."""

    def __init__(self) -> None:
        self._runners: tuple[RunnerProcess, ...] = ()
        self.lock = threading.RLock()
        self.claims: dict[str, _RunnerClaim] = {}
        #: The runners the host declares that were left unbuilt by their own errors; the host serves without them.
        self.halted: tuple[HaltedRunner, ...] = ()

    def current(self) -> tuple[RunnerProcess, ...]:
        return self._runners

    def hold(self, runners: tuple[RunnerProcess, ...]) -> None:
        self._runners = runners

    def halted_runners(self) -> tuple[HaltedRunner, ...]:
        """The runners halted now — read on each call, since a host's runner set changes while it runs."""
        return self.halted


class NoDrivers:
    """The drivers of a runner on a ``stepped`` host, which passes only on request."""

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None


@collaborator
@dataclass
class LiveRunner[W: IWiredRunner, R: IRunnerResume]:
    """One runner the host runs: its graph and resume hooks, then its wiring and drivers once it is served."""

    runner: RunnerProcess
    resume: R
    wired: W | None = None
    drivers: IRunnerDrivers | None = None
    #: Its child scope; ``None`` under a set bound to no :class:`IRunnerChildren`.
    child: OwnedChild | None = None
    #: Whether its startup steps ran, so its shutdown marks its in-flight leases.
    started_up: bool = False
    drivers_stopped: bool = False
    quiesced: bool = False

    @property
    def runner_id(self) -> str:
        return self.runner.runner_id


@collaborator
@dataclass
class _RunnerClaim:
    owner: object
    runner: RunnerProcess | None = None
    child: OwnedChild | None = None
    booting: bool = False
    opening: bool = False

    def matches(self, runner: RunnerProcess | None, child: OwnedChild | None) -> bool:
        return (runner is not None and self.runner is runner) or (child is not None and self.child is child)


class HostRunnerSet[B: StartableRunner, W: IWiredRunner, R: IRunnerResume]:
    """The host's live runners. Every change to the roster's runners, the app's registry and each runner's drivers
    and clients goes through here, under one lock, so the host tick and a request never see a runner half-placed.

    It alone opens and closes runner children. Bound to no :class:`IRunnerChildren`, it opens none."""

    def __init__(self, roster: HostRunnerRoster) -> None:
        self._lock = threading.RLock()
        self._roster = roster
        self._roster_lock = self._roster.lock
        self._live: dict[str, LiveRunner[W, R]] = {}
        self._opener: IRunnerChildren[B] | None = None
        self._closed = False
        self._closed_graphs: dict[int, weakref.ReferenceType[RunnerProcess]] = {}
        self._children: dict[int, tuple[OwnedChild, RunnerProcess | None]] = {}
        self._condition = threading.Condition(self._lock)
        self._opening: dict[int, int] = {}
        self._closing_graphs: dict[int, int] = {}
        self._retiring: dict[int, int] = {}
        self._retirement_locks: dict[str, threading.RLock] = {}
        self._retirement_owners: dict[str, int] = {}
        self._closing_all: int | None = None
        self._stopping: int | None = None

    def bind(self, children: IRunnerChildren[B]) -> None:
        """Open runner children through ``children`` from now on."""
        self._opener = children

    def active_on_this_thread(self) -> bool:
        """Whether closing the parent here would run ahead of this thread's own set operation."""
        thread = threading.get_ident()
        return (
            thread in self._opening
            or thread in self._retiring
            or thread in tuple(self._closing_graphs.values())
            or self._closing_all == thread
            or self._stopping == thread
        )

    def child_of(self, runner_id: str) -> OwnedChild | None:
        """The child holding ``runner_id``'s services — opened by this set, or by another over the same roster;
        ``None`` for a runner the host holds no child of."""
        with self._lock:
            live = self._live.get(runner_id)
            if live is not None and live.child is not None:
                return live.child
            for child, runner in self._children.values():
                if runner is not None and runner.runner_id == runner_id:
                    return child
        with self._roster_lock:
            claim = self._roster.claims.get(runner_id)
            return claim.child if claim is not None else None

    def open_runner(self, built: B) -> OwnedChild | None:
        """A new child scope for ``built``, owned by its runner id, with the eager types built; ``None`` when unbound.

        A child whose eager types fail is closed before the failure is raised. Refused after :meth:`close_all`."""
        thread = threading.get_ident()
        with self._condition:
            if self._closed:
                raise RuntimeError(f"runner {built.id}: the host's runners are closed")
            opener = self._opener
            if opener is None:
                return None
            self._opening[thread] = self._opening.get(thread, 0) + 1
        try:
            child = opener.open(built)
            with self._lock:
                self._children[id(child)] = (child, None)

            def composed(runner: RunnerProcess) -> None:
                with self._lock:
                    self._children[id(child)] = (child, runner)

            try:
                opener.build_eager(child, composed)
            except BaseException as failure:
                with self._lock:
                    _, runner = self._children.get(id(child), (child, None))
                close_after(functools.partial(self.close_graph, runner, child, exception=failure), failure)
                raise
            return child
        finally:
            with self._condition:
                self._opening[thread] -= 1
                if not self._opening[thread]:
                    del self._opening[thread]
                self._condition.notify_all()

    def open_composed(self, built: B, *, reservation: _RunnerClaim | None = None) -> tuple[RunnerProcess, OwnedChild]:
        """Open ``built``'s child and read the runner it composes; a failure closes the child. Refused unbound."""
        thread = threading.get_ident()
        with self._condition:
            if self._closed:
                raise RuntimeError(f"runner {built.id}: the host's runners are closed")
            self._opening[thread] = self._opening.get(thread, 0) + 1
        claim = reservation if reservation is not None else _RunnerClaim(self)
        try:
            with self._roster_lock:
                if reservation is None:
                    if built.id in self._roster.claims or any(r.runner_id == built.id for r in self._roster.current()):
                        raise RuntimeError(f"runner {built.id}: already held by the host")
                    self._roster.claims[built.id] = claim
                elif self._roster.claims.get(built.id) is not claim or claim.opening:
                    raise RuntimeError(f"runner {built.id}: already held by the host")
                claim.opening = True
            child = self.open_runner(built)
            opener = self._opener
            if child is None or opener is None:
                raise RuntimeError(f"runner {built.id}: the host's runners open no child")
            with self._roster_lock:
                claim.child = child
            try:
                runner = opener.compose(child)
                with self._roster_lock:
                    claim.runner = runner
                with self._lock:
                    self._children[id(child)] = (child, runner)
                return runner, child
            except BaseException as failure:
                close_after(functools.partial(self.close_graph, None, child, exception=failure), failure)
                raise
        except BaseException:
            with self._roster_lock:
                if self._roster.claims.get(built.id) is claim:
                    del self._roster.claims[built.id]
            raise
        finally:
            with self._condition:
                self._opening[thread] -= 1
                if not self._opening[thread]:
                    del self._opening[thread]
                self._condition.notify_all()

    def close_graph(
        self, runner: RunnerProcess | None, child: OwnedChild | None, *, exception: BaseException | None = None
    ) -> None:
        """Close one runner's child, whose resources close in reverse construction order. ``runner`` is ``None`` for
        a child opened for a runner that was never composed."""
        thread = threading.get_ident()
        with self._roster_lock:
            if runner is not None:
                claim = self._roster.claims.get(runner.runner_id)
                if claim is not None and claim.owner is not self and claim.runner is runner:
                    return
        keys = tuple(id(value) for value in (runner, child) if value is not None)
        with self._condition:
            while any(key in self._closing_graphs and self._closing_graphs[key] != thread for key in keys):
                self._condition.wait()
            if any(self._closing_graphs.get(key) == thread for key in keys):
                return
            if runner is not None:
                if id(runner) in self._closed_graphs:
                    return
                runner_key = id(runner)

                def forget(ref: weakref.ReferenceType[RunnerProcess]) -> None:
                    with self._lock:
                        if self._closed_graphs.get(runner_key) is ref:
                            del self._closed_graphs[runner_key]

                self._closed_graphs[runner_key] = weakref.ref(runner, forget)
            for key in keys:
                self._closing_graphs[key] = thread
            if child is not None:
                self._children.pop(id(child), None)
        try:
            if child is not None:
                if exception is None:
                    child.close()
                else:
                    child.close(exception)
        finally:
            with self._roster_lock:
                for runner_id, claim in tuple(self._roster.claims.items()):
                    if (
                        claim.owner is self
                        and not claim.booting
                        and runner_id not in self._live
                        and claim.matches(runner, child)
                    ):
                        del self._roster.claims[runner_id]
            with self._condition:
                for key in keys:
                    del self._closing_graphs[key]
                self._condition.notify_all()

    def live(self) -> tuple[LiveRunner[W, R], ...]:
        """Every live runner, in the host's runner order."""
        with self._lock:
            ids = [runner.runner_id for runner in self._roster.current() if runner.runner_id in self._live]
            return tuple(self._live[key] for key in (*ids, *(key for key in self._live if key not in ids)))

    def get(self, runner_id: str) -> LiveRunner[W, R] | None:
        with self._lock:
            return self._live.get(runner_id)

    def running(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._live)

    def place(self, live: LiveRunner[W, R]) -> None:
        """Hold ``live`` live, its runner among the host's runners. Refused after :meth:`close_all`, which would
        never close it: its caller still owns it."""
        runner = live.runner
        with self._lock:
            if self._closed:
                raise RuntimeError(f"runner {runner.runner_id}: the host's runners are closed")
            with self._roster_lock:
                claim = self._roster.claims.get(runner.runner_id)
                if (
                    (claim is not None and (claim.owner is not self or claim.runner is not runner))
                    or (runner.runner_id in self._live)
                    or any(held.runner_id == runner.runner_id and held is not runner for held in self._roster.current())
                ):
                    raise RuntimeError(f"runner {runner.runner_id}: already held by the host")
                if claim is None:
                    self._roster.claims[runner.runner_id] = _RunnerClaim(self, runner, live.child)
                self._live[runner.runner_id] = live
                if all(held.runner_id != runner.runner_id for held in self._roster.current()):
                    self._roster.hold((*self._roster.current(), runner))
                self._roster.halted = tuple(halted for halted in self._roster.halted if halted.id != runner.runner_id)

    def reserve_graph(self, runner: RunnerProcess, child: OwnedChild | None) -> None:
        """Claim a precomposed graph before any of its wiring runs."""
        with self._roster_lock:
            claim = self._roster.claims.get(runner.runner_id)
            if claim is not None:
                if (
                    claim.owner is self
                    and claim.runner is runner
                    and not claim.booting
                    and runner.runner_id not in self._live
                ):
                    claim.booting = True
                    return
                raise RuntimeError(f"runner {runner.runner_id}: already held by the host")
            if any(held.runner_id == runner.runner_id and held is not runner for held in self._roster.current()):
                raise RuntimeError(f"runner {runner.runner_id}: already held by the host")
            self._roster.claims[runner.runner_id] = _RunnerClaim(self, runner, child, booting=True)

    def finish_boot(self, runner: RunnerProcess) -> None:
        with self._roster_lock:
            claim = self._roster.claims.get(runner.runner_id)
            if claim is not None and claim.owner is self and claim.runner is runner:
                claim.booting = False
                if runner.runner_id not in self._live:
                    del self._roster.claims[runner.runner_id]

    def claimed(self, runner_id: str) -> bool:
        with self._roster_lock:
            return runner_id in self._roster.claims

    @contextlib.contextmanager
    def reserve_batch(self, ids: Sequence[str]) -> Generator[dict[str, _RunnerClaim]]:
        """Reserve a whole boot batch before composing any runner."""
        with self.starting() as admitted:
            if not admitted:
                raise RuntimeError("the host's runners are closed")
            with self._roster_lock:
                held = set(self._roster.claims) | {runner.runner_id for runner in self._roster.current()}
                for runner_id in ids:
                    if runner_id in held:
                        raise RuntimeError(f"runner {runner_id}: already held by the host")
                    held.add(runner_id)
                claims = {runner_id: _RunnerClaim(self) for runner_id in ids}
                self._roster.claims.update(claims)
            try:
                yield claims
            finally:
                with self._roster_lock:
                    for runner_id, claim in claims.items():
                        if self._roster.claims.get(runner_id) is claim and claim.runner is None:
                            del self._roster.claims[runner_id]

    @contextlib.contextmanager
    def unclaimed(self, runner_id: str) -> Generator[bool]:
        """Keep a roster mutation behind any claim for this id."""
        with self._roster_lock:
            yield runner_id not in self._roster.claims

    def remove(self, runner_id: str) -> LiveRunner[W, R] | None:
        """Drop ``runner_id`` from the host's runners; the live runner it was, if any."""
        with self._lock:
            live = self._live.pop(runner_id, None)
            with self._roster_lock:
                if live is not None:
                    self._roster.hold(tuple(runner for runner in self._roster.current() if runner is not live.runner))
                    claim = self._roster.claims.get(runner_id)
                    if claim is not None and claim.owner is self and claim.runner is live.runner:
                        del self._roster.claims[runner_id]
            return live

    def serve(self, live: LiveRunner[W, R], start: IRunnerStart[W, R]) -> None:
        """Wire ``live``'s routes and stepper, then serve it and start its drivers as one change."""
        with self.starting() as admitted:
            if not admitted:
                raise RuntimeError(f"runner {live.runner_id}: the host's runners are closed")
            wired = start.wire(live.runner, live.child)
            with self._lock:
                live.wired = wired
                start.serve(live.runner, wired)
                live.drivers = start.drive(live.runner, wired)

    @contextlib.contextmanager
    def starting(self) -> Generator[bool]:
        """Keep shutdown behind startup or wiring until the runner is fully placed or served."""
        thread = threading.get_ident()
        with self._condition:
            admitted = not self._closed
            if admitted:
                self._opening[thread] = self._opening.get(thread, 0) + 1
        try:
            yield admitted
        finally:
            if admitted:
                with self._condition:
                    self._opening[thread] -= 1
                    if not self._opening[thread]:
                        del self._opening[thread]
                    self._condition.notify_all()

    def abandon(self, runner_id: str, start: IRunnerStart[W, R]) -> None:
        """Undo a start that failed after its runner was placed: withdraw it, stop and close what it got, and drop it
        from the host's runners. Its graph closes before its wiring. Its sealed token stays — it is not retired."""
        with self.retire_one(runner_id) as live:
            if live is None:
                return
            start.withdraw(runner_id)
            # Unwound last-registered first: the drivers, then the graph, then the wiring.
            with contextlib.ExitStack() as closing:
                closing.callback(self.remove, runner_id)
                if live.wired is not None:
                    closing.callback(live.wired.close)
                closing.callback(self.close_graph, live.runner, live.child)
                if live.drivers is not None:
                    closing.callback(live.drivers.stop)

    @contextlib.contextmanager
    def retiring(self) -> Generator[bool]:
        """Keep shutdown behind a whole removal, including work before its graph closes."""
        thread = threading.get_ident()
        with self._condition:
            admitted = not self._closed
            if admitted:
                self._retiring[thread] = self._retiring.get(thread, 0) + 1
        try:
            yield admitted
        finally:
            if admitted:
                with self._condition:
                    self._retiring[thread] -= 1
                    if not self._retiring[thread]:
                        del self._retiring[thread]
                    self._condition.notify_all()

    @contextlib.contextmanager
    def retire_one(self, runner_id: str) -> Generator[LiveRunner[W, R] | None]:
        """Serialize retirement of the live graph observed by this caller."""
        with self.retiring() as admitted:
            if not admitted:
                yield None
                return
            with self._lock:
                live = self._live.get(runner_id)
                lock = self._retirement_locks.setdefault(runner_id, threading.RLock())
            with lock:
                thread = threading.get_ident()
                if self._retirement_owners.get(runner_id) == thread:
                    yield None
                    return
                self._retirement_owners[runner_id] = thread
                try:
                    yield live if live is not None and self.get(runner_id) is live else None
                finally:
                    del self._retirement_owners[runner_id]

    def halted(self) -> tuple[HaltedRunner, ...]:
        """The host's halted runners now."""
        return self._roster.halted

    def halt(self, halted: HaltedRunner) -> None:
        """Hold ``halted`` among the host's halted runners, in place of any of its id."""
        with self._roster_lock:
            self._roster.halted = (*(held for held in self._roster.halted if held.id != halted.id), halted)

    def unhalt(self, runner_id: str) -> None:
        """Stop holding ``runner_id`` among the host's halted runners."""
        with self._roster_lock:
            self._roster.halted = tuple(held for held in self._roster.halted if held.id != runner_id)

    def stop_all(self, *, mark: bool) -> list[str]:
        """Stop every live runner's drivers, wait out its in-flight pass, then — with ``mark`` — mark its in-flight
        leases for restart-resume and drain their workers; the shutdown's messages. Its graph and wiring stay for
        :meth:`close_all`."""
        thread = threading.get_ident()
        with self._condition:
            while self._stopping is not None and self._stopping != thread:
                self._condition.wait()
            if self._stopping == thread:
                return []
            self._stopping = thread
        try:
            return self._stop_all(mark=mark)
        finally:
            with self._condition:
                self._stopping = None
                self._condition.notify_all()

    def _stop_all(self, *, mark: bool) -> list[str]:
        said: list[str] = []
        live = self.live()
        failure: BaseException | None = None
        for runner in reversed(live):
            if runner.drivers is not None and not runner.drivers_stopped:
                runner.drivers_stopped = True
                try:
                    runner.drivers.stop()
                except BaseException as cleanup:
                    if failure is None:
                        failure = cleanup
                    else:
                        failure.add_note(f"stopping another runner also failed: {cleanup!r}")
        for runner in live:
            if runner.wired is not None and not runner.quiesced:
                runner.quiesced = True
                try:
                    runner.wired.quiesce()
                except BaseException as cleanup:
                    if failure is None:
                        failure = cleanup
                    else:
                        failure.add_note(f"quiescing another runner also failed: {cleanup!r}")
        if mark:
            for runner in live:
                if runner.started_up and (marked := runner.resume.on_shutdown()):
                    said.append(f"marked {marked} in-flight lease(s) for restart-resume")
        if failure is not None:
            raise failure
        return said

    def close_all(self) -> None:
        """Close every live runner's graph, then its wiring, attempting each, and refuse further opens. Later calls do
        nothing."""
        thread = threading.get_ident()
        with self._condition:
            while self._closing_all is not None and self._closing_all != thread:
                self._condition.wait()
            if self._closed or self._closing_all == thread:
                return
            self._closed = True
            self._closing_all = thread
            while any(owner != thread for owner in (*self._opening, *self._retiring)):
                self._condition.wait()
        failure: BaseException | None = None
        try:
            try:
                self.stop_all(mark=False)
            except BaseException as cleanup:
                failure = cleanup
            with self._lock:
                lives = self.live()
                children = tuple(self._children.values())
            closers: list[Callable[[], None]] = []
            for live in reversed(lives):
                closers.append(functools.partial(self.close_graph, live.runner, live.child))
                if live.wired is not None:
                    closers.append(live.wired.close)
            for child, runner in reversed(children):
                if not any(live.child is child for live in lives) and thread not in self._opening:
                    closers.append(functools.partial(self.close_graph, runner, child))
            for close in closers:
                try:
                    close()
                except BaseException as cleanup:
                    if failure is None:
                        failure = cleanup
                    else:
                        failure.add_note(f"closing another runner resource also failed: {cleanup!r}")
            for live in lives:
                self.remove(live.runner_id)
            with self._condition:
                while any(owner != thread for owner in self._closing_graphs.values()):
                    self._condition.wait()
        finally:
            with self._condition:
                self._closing_all = None
                self._condition.notify_all()
        if failure is not None:
            raise failure


class HostRunnerSets:
    """The host's factory of live runner sets over its roster: each attached root opens its own, every one over the
    one roster."""

    def __init__(self, roster: HostRunnerRoster) -> None:
        self._roster = roster

    def open(self) -> HostRunnerSet[Any, Any, Any]:
        return HostRunnerSet(self._roster)


def close_after(close: Callable[[], None], failure: BaseException) -> None:
    """Close what ``failure`` abandoned; a cleanup error is noted on it rather than raised over it."""
    try:
        close()
    except Exception as cleanup:
        failure.add_note(f"closing the runner after it also failed: {cleanup!r}")


@contextlib.contextmanager
def _start_step(runner_id: str, step: RunnerStartStep) -> Generator[None, None, None]:
    try:
        yield
    except RunnerStartFailed:
        raise
    except Exception as exc:
        raise RunnerStartFailed(runner_id, step, str(exc) or type(exc).__name__) from exc


def run_startup_steps[W: IWiredRunner, R: IRunnerResume](live: LiveRunner[W, R], start: IRunnerStart[W, R]) -> None:
    """``live``'s per-runner startup steps, in the boot's order: the worker-shell refusal, the rejected-tracing
    announcement, its worker-scratch reconcile, then crash-orphan marking, takeover recovery and session reconcile —
    all before any of its passes or requests can begin. Raises :class:`RunnerStartFailed` naming the step."""
    runner_id = live.runner_id
    with _start_step(runner_id, "worker_shell"):
        start.check_worker_shell(live.runner, live.child)
    with _start_step(runner_id, "tracing"):
        start.announce_rejected_tracing(live.runner, live.child)
    with _start_step(runner_id, "worker_scratch"):
        start.reconcile_scratch(runner_id)
    with _start_step(runner_id, "resume"):
        if resumable := live.resume.on_startup():
            start.announce(
                StartupNote(
                    "marked crash-interrupted leases for restart-resume",
                    runner_id,
                    resumable,
                    f"marked {resumable} crash-interrupted lease(s) for restart-resume",
                )
            )
    live.started_up = True
    # After the marking, which skips a held lease; before any thread or request can begin an entry.
    with _start_step(runner_id, "takeovers"):
        if interrupted := live.resume.recover_takeovers():
            start.announce(
                StartupNote(
                    "ended crash-interrupted takeovers",
                    runner_id,
                    interrupted,
                    f"ended {interrupted} takeover(s) a crash interrupted mid-entry",
                )
            )
    # After the takeovers settle, and before any thread can dispatch a restart resume.
    with _start_step(runner_id, "sessions"):
        if stopped := live.resume.reconcile_sessions():
            start.announce(
                StartupNote(
                    "stopped turns a crash left running without a worker",
                    runner_id,
                    stopped,
                    f"stopped {stopped} turn(s) a crash left running without a worker",
                )
            )


def serve_runner[B: StartableRunner, W: IWiredRunner, R: IRunnerResume](
    live: LiveRunner[W, R], runners: HostRunnerSet[B, W, R], start: IRunnerStart[W, R]
) -> None:
    """Serve a started ``live`` runner: wire its routes and stepper, register it, and start its drivers."""
    with _start_step(live.runner_id, "serve"):
        runners.serve(live, start)


@collaborator
@dataclass(frozen=True)
class StartingRunner[B: StartableRunner, W: IWiredRunner, R: IRunnerResume]:
    """A runner composed, its startup steps run and placed among the host's runners, not yet served: the caller
    reports the host once between preparing a batch and running it, so a runner the hub released is told so before its
    first tick."""

    live: LiveRunner[W, R]
    runners: HostRunnerSet[B, W, R]
    start: IRunnerStart[W, R]

    @property
    def runner_id(self) -> str:
        return self.live.runner_id

    def run(self) -> None:
        """Serve the runner and start its drivers. Raises :class:`RunnerStartFailed`."""
        serve_runner(self.live, self.runners, self.start)


def start_runner[B: StartableRunner, W: IWiredRunner, R: IRunnerResume](
    built: B, start: IRunnerStart[W, R], runners: HostRunnerSet[B, W, R]
) -> StartingRunner[B, W, R]:
    """Open ``built``'s child, which composes its runner, run its startup steps, and place it among the host's
    runners. Raises :class:`RunnerStartFailed` naming the step, with nothing of the runner left behind."""
    with runners.starting() as admitted:
        with _start_step(built.id, "compose"):
            if not admitted:
                raise RuntimeError(f"runner {built.id}: the host's runners are closed")
            runner, child = runners.open_composed(built)
        try:
            live = LiveRunner[W, R](runner, start.resume(runner, child), child=child)
            run_startup_steps(live, start)
            with _start_step(built.id, "serve"):
                runners.place(live)
        except BaseException as failure:
            close_after(functools.partial(runners.close_graph, runner, child), failure)
            raise
        return StartingRunner(live, runners, start)


def drain_runner[B: StartableRunner, W: IWiredRunner, R: IRunnerResume](
    tokens: IWriteHubTokenRepository, runners: HostRunnerSet[B, W, R], start: IRunnerStart[W, R], runner_id: str
) -> bool:
    """Remove one retired runner, touching no other: withdraw its routes, stop its drivers, wait out its in-flight
    pass, mark and drain its workers, close its graph then its wiring, drop it from the host's runners, then delete its
    sealed token. Its identity and settings rows stay. Whether it was running."""
    with runners.retire_one(runner_id) as live:
        if live is None:
            return False
        start.withdraw(runner_id)
        if live.drivers is not None:
            live.drivers.stop()
        if live.wired is not None:
            live.wired.quiesce()
        with contextlib.ExitStack() as draining:
            # Unwound last-registered first: the shutdown marking, then the graph, wiring, removal and token.
            draining.callback(runners.remove, runner_id)
            draining.callback(tokens.drop, runner_id)
            if live.wired is not None:
                draining.callback(live.wired.close)
            draining.callback(runners.close_graph, live.runner, live.child)
            if live.started_up:
                live.resume.on_shutdown()
        get_logger("winter_fleet.runner.host").info("drained a retired runner", runner_id=runner_id)
        return True


@dataclass
class HostRunnerReconcile[B: StartableRunner, W: IWiredRunner, R: IRunnerResume]:
    """The host tick's reconcile of its live runners against the store's hosted ones: it starts each active runner not
    running — retrying a failed start — and drains each retired runner still running; a retired runner's leftover
    sealed token is deleted. A runner that fails to start is held in ``failures`` and left unstarted, and its
    neighbours keep ticking."""

    roster: IReadHostedRunnerRepository
    tokens: IWriteHubTokenRepository
    #: Reports the host to its hub, as the host tick in force at the call does.
    report: Callable[[], None]
    runners: HostRunnerSet[B, W, R]
    source: IHostedRunnerSource[B]
    failures: RunnerStartFailures
    _start: IRunnerStart[W, R] | None = field(default=None, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def bind(self, start: IRunnerStart[W, R], runners: HostRunnerSet[B, W, R]) -> None:
        """Start and withdraw runners through ``start``, the serving app's, from now on; bound once. ``runners`` is
        that app's set, refused unless it is the one this reconcile drains."""
        if runners is not self.runners:
            raise RuntimeError("the runner reconcile drains another root's runner set than the app serves")
        if self._start is start:
            return
        if self._start is not None:
            raise RuntimeError("the runner reconcile is already bound to an app's start")
        self._start = start

    @property
    def start(self) -> IRunnerStart[W, R]:
        return self._bound_start()

    def _bound_start(self) -> IRunnerStart[W, R]:
        if self._start is None:
            raise RuntimeError("the runner reconcile is not bound to an app's start")
        return self._start

    def run(self) -> None:
        with self._lock:
            roster = self.roster.roster()
            retired = roster.retired
            plan = reconcile(roster.active, retired, self.runners.running(), self.failures.failed())
            for runner_id in plan.forget_failures:
                self.failures.clear(runner_id)
            for runner_id in plan.drain:
                drain_runner(self.tokens, self.runners, self.start, runner_id)
            # A retired runner not running — retired while the host was stopped, or halted — is withdrawn and its
            # leftover token dropped; only one still holding a token costs the tick a write.
            stale = retired - self.runners.running()
            for runner_id in sorted(stale & self.tokens.held_runner_ids()):
                with self.runners.unclaimed(runner_id) as unclaimed:
                    if not unclaimed:
                        continue
                    self.start.withdraw(runner_id)
                    self.tokens.drop(runner_id)
            for runner_id in sorted(stale & {runner.id for runner in self.runners.halted() if runner.id is not None}):
                with self.runners.unclaimed(runner_id) as unclaimed:
                    if not unclaimed:
                        continue
                    self.start.withdraw(runner_id)
                    self.runners.unhalt(runner_id)
            starting = [prepared for runner_id in plan.start if (prepared := self._prepare(runner_id)) is not None]
            if not starting:
                return
            # One report between preparing the batch and running it: a runner the hub released claims nothing.
            self.report()
            for prepared in starting:
                try:
                    prepared.run()
                except RunnerStartFailed as exc:
                    try:
                        self.runners.abandon(prepared.runner_id, self.start)
                    except Exception:  # the start failure is the one held; its siblings still start
                        get_logger("winter_fleet.runner.host").exception(
                            "closing a runner that failed to start also failed", runner_id=prepared.runner_id
                        )
                    self._failed(prepared.runner_id, exc)
                else:
                    self.failures.clear(prepared.runner_id)
                    get_logger("winter_fleet.runner.host").info("started a hosted runner", runner_id=prepared.runner_id)

    def _prepare(self, runner_id: str) -> StartingRunner[B, W, R] | None:
        if self.runners.claimed(runner_id):
            return None
        try:
            with _start_step(runner_id, "seed"):
                built = self.source.built(runner_id)
                if isinstance(built, HaltedRunner):
                    raise RunnerStartFailed(runner_id, "seed", "; ".join(built.errors))
            return start_runner(built, self.start, self.runners)
        except RunnerStartFailed as exc:
            self._failed(runner_id, exc)
            return None

    def _failed(self, runner_id: str, exc: RunnerStartFailed) -> None:
        with self.runners.unclaimed(runner_id) as unclaimed:
            if not unclaimed:
                return
            self._hold_failure(runner_id, exc)

    def _hold_failure(self, runner_id: str, exc: RunnerStartFailed) -> None:
        failure = RunnerStartFailure(exc.step, exc.error)
        if self.failures.hold(runner_id, failure):
            get_logger("winter_fleet.runner.host").error(
                "a hosted runner failed to start", runner_id=runner_id, step=exc.step, detail=exc.error
            )
        name = next((runner.name for runner in self.runners.halted() if runner.id == runner_id), runner_id)
        halted = HaltedRunner(name, runner_id, (f"failed to start at {exc.step}: {exc.error}",))
        self.runners.halt(halted)
        self.start.halt(halted)
