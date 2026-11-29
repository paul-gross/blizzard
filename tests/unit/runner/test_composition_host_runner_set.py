"""``HostRunnerSet``'s runner children: each closed once, before its runner's wiring (unit tier)."""

from __future__ import annotations

import gc
import threading
import weakref
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, NoReturn, cast

import pytest

import blizzard.runner.app as runner_app
import blizzard.runner.composition as composition
from blizzard.foundation.registry.interface import Lifetime, ScopeClosed
from blizzard.foundation.registry.internal.recording import RecordingRegistry
from blizzard.foundation.registry.scopes import OwnedChild, ScopeValues
from blizzard.runner.composition import (
    HostProcess,
    HostRunnerSet,
    IRunnerStart,
    LiveRunner,
    RunnerProcess,
    RunnerStartFailed,
    drain_runner,
    start_runner,
)
from blizzard.runner.host_config import BuiltRunner, HostConfig
from tests.support.host_runner_graph import (
    Borrowed,
    FakeResume,
    FakeRunner,
    FakeWiring,
    HostResource,
    Journal,
    Rig,
    RunnerResource,
    RunnerService,
    built_runner,
    host_rig,
)


@dataclass
class _Fuse:
    """Whether :class:`_Bomb` fails to initialize."""

    armed: bool = True


class _Bomb:
    """What fails to initialize while its fuse is armed."""


class _RollbackResource:
    pass


def _with_bomb(fuse: _Fuse) -> Callable[[RecordingRegistry], None]:
    def open_bomb() -> _Bomb:
        if fuse.armed:
            raise RuntimeError("initialization failed")
        return _Bomb()

    def register(registry: RecordingRegistry) -> None:
        registry.factory(open_bomb, lifetime=Lifetime.RUNNER)

    return register


class _Start:
    """The start seams a closure path reaches."""

    def __init__(self, journal: Journal) -> None:
        self.journal = journal

    def resume(self, runner: RunnerProcess) -> FakeResume:
        return FakeResume()

    def withdraw(self, runner_id: str) -> None:
        self.journal.note(f"withdraw:{runner_id}")


class _RefusingResume(_Start):
    def resume(self, runner: RunnerProcess) -> NoReturn:
        raise ValueError("no resume")


def _seams(start: _Start) -> IRunnerStart[FakeWiring, FakeResume]:
    return cast("IRunnerStart[FakeWiring, FakeResume]", start)


class _Drivers:
    def __init__(self, journal: Journal, runner_id: str) -> None:
        self.journal = journal
        self.runner_id = runner_id

    def start(self) -> None:
        return None

    def stop(self) -> None:
        self.journal.note(f"drivers:{self.runner_id}")


def _compose_with(
    monkeypatch: pytest.MonkeyPatch, runner_for: Callable[[str], object], then: Callable[[], None] = lambda: None
) -> None:
    """Compose each built runner as ``runner_for`` its id, running ``then`` first."""

    def compose(host_config: HostConfig, host: HostProcess, built: BuiltRunner, **kwargs: object) -> object:
        then()
        return runner_for(built.id)

    monkeypatch.setattr(composition, "compose_runner", compose)


def _compose_fake(journal: Journal, monkeypatch: pytest.MonkeyPatch) -> None:
    _compose_with(monkeypatch, lambda runner_id: FakeRunner(runner_id, journal))


def _no_startup_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_steps(live: LiveRunner[FakeWiring, FakeResume], start: IRunnerStart[FakeWiring, FakeResume]) -> None:
        return None

    monkeypatch.setattr(composition, "run_startup_steps", no_steps)


def _start(rig: Rig, start: _Start) -> None:
    start_runner(built_runner("rn_1"), _seams(start), rig.root.runners)


def test_a_drain_closes_the_child_then_the_wiring_once() -> None:
    rig = host_rig()
    rig.place("rn_1", _Drivers(rig.journal, "rn_1"))
    dropped: list[str] = []
    host = SimpleNamespace(host_stores=SimpleNamespace(hub_tokens=SimpleNamespace(drop=dropped.append)))

    assert drain_runner(cast("HostProcess", host), rig.root.runners, _seams(_Start(rig.journal)), "rn_1")
    rig.root.close()

    assert rig.journal.of("rn_1") == ["withdraw:rn_1", "drivers:rn_1", "graph:rn_1", "child:rn_1", "wiring:rn_1"]


def test_an_abandon_closes_the_child_then_the_wiring_once() -> None:
    rig = host_rig()
    rig.place("rn_1", _Drivers(rig.journal, "rn_1"))

    rig.root.runners.abandon("rn_1", _seams(_Start(rig.journal)))
    rig.root.close()

    assert rig.journal.of("rn_1") == ["withdraw:rn_1", "drivers:rn_1", "graph:rn_1", "child:rn_1", "wiring:rn_1"]
    assert rig.root.runners.get("rn_1") is None


def test_an_open_after_close_all_is_refused() -> None:
    rig = host_rig()
    rig.root.runners.close_all()

    with pytest.raises(RuntimeError, match="closed"):
        rig.root.runners.open_runner(built_runner("rn_1"))
    rig.root.close()


def test_a_set_bound_to_no_parent_scope_opens_no_child() -> None:
    runners = HostRunnerSet[FakeWiring, FakeResume](cast("HostProcess", Borrowed(Journal())))

    assert runners.open_runner(built_runner("rn_1")) is None


def test_a_child_whose_eager_types_fail_is_closed_and_the_next_attempt_opens_a_new_one() -> None:
    fuse = _Fuse()
    rig = host_rig(eager=(RunnerResource, _Bomb), extra=_with_bomb(fuse))

    with pytest.raises(RuntimeError, match="initialization failed"):
        rig.root.runners.open_runner(built_runner("rn_1"))
    assert rig.journal.of("rn_1") == ["child:rn_1"]
    assert rig.root.runners.live() == ()

    fuse.armed = False
    child = rig.open("rn_1")

    child.resolver.get(RunnerService)
    assert rig.journal.of("rn_1") == ["child:rn_1", "built:rn_1"]
    rig.root.close()


def test_failed_eager_open_passes_the_failure_to_resource_finalizers() -> None:
    seen: list[BaseException | None] = []

    def resource() -> Generator[_RollbackResource, BaseException | None, None]:
        seen.append((yield _RollbackResource()))

    def register(registry: RecordingRegistry) -> None:
        registry.resource(resource, lifetime=Lifetime.RUNNER)
        _with_bomb(_Fuse())(registry)

    rig = host_rig(eager=(_RollbackResource, _Bomb), extra=register)
    with pytest.raises(RuntimeError, match="initialization failed") as failed:
        rig.open("rn_1")
    assert seen == [failed.value]
    rig.root.close()


def test_failed_lazy_composition_passes_the_failure_to_resource_finalizers(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[BaseException | None] = []

    def resource() -> Generator[_RollbackResource, BaseException | None, None]:
        seen.append((yield _RollbackResource()))

    def register(registry: RecordingRegistry) -> None:
        registry.resource(resource, lifetime=Lifetime.RUNNER)

    rig = host_rig(eager=(), extra=register)
    open_child = composition.open_child

    def open_with_resource(parent: OwnedChild, *, lifetime: Lifetime, owner: str, values: ScopeValues) -> OwnedChild:
        child = open_child(parent, lifetime=lifetime, owner=owner, values=values)
        child.resolver.get(_RollbackResource)
        return child

    def refuse() -> None:
        raise RuntimeError("lazy composition failed")

    monkeypatch.setattr(composition, "open_child", open_with_resource)
    _compose_with(monkeypatch, lambda runner_id: None, then=refuse)
    with pytest.raises(RuntimeError, match="lazy composition failed") as failed:
        rig.root.runners.open_composed(built_runner("rn_1"))
    assert seen == [failed.value]
    rig.root.close()


def test_a_start_whose_eager_types_fail_fails_compose_and_places_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = host_rig(eager=(RunnerResource, _Bomb), extra=_with_bomb(_Fuse()))
    _compose_fake(rig.journal, monkeypatch)

    with pytest.raises(RunnerStartFailed) as failed:
        _start(rig, _Start(rig.journal))

    assert failed.value.step == "compose"
    assert rig.root.runners.live() == ()
    assert rig.journal.of("rn_1") == ["child:rn_1"]
    rig.root.close()


def test_a_failed_composition_closes_the_child_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = host_rig()

    def refuse() -> None:
        raise RuntimeError("bad entry")

    _compose_with(monkeypatch, lambda runner_id: None, then=refuse)

    with pytest.raises(RunnerStartFailed) as failed:
        _start(rig, _Start(rig.journal))

    assert (failed.value.step, failed.value.error) == ("compose", "bad entry")
    assert rig.journal.of("rn_1") == ["child:rn_1"]
    rig.root.close()


def test_a_start_failing_before_placement_closes_the_graph_then_the_child(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = host_rig()
    _compose_fake(rig.journal, monkeypatch)

    with pytest.raises(ValueError, match="no resume"):
        _start(rig, _RefusingResume(rig.journal))
    rig.root.close()

    assert rig.journal.of("rn_1") == ["graph:rn_1", "child:rn_1"]


def test_a_start_that_loses_to_close_all_is_refused_at_placement_and_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = host_rig()
    _compose_with(monkeypatch, lambda runner_id: FakeRunner(runner_id, rig.journal), then=rig.root.runners.close_all)
    _no_startup_steps(monkeypatch)

    with pytest.raises(RunnerStartFailed) as failed:
        _start(rig, _Start(rig.journal))

    assert failed.value.step == "serve"
    assert rig.root.runners.live() == ()
    assert rig.journal.of("rn_1") == ["graph:rn_1", "child:rn_1"]
    rig.root.close()


def test_a_cleanup_failure_does_not_mask_the_start_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = host_rig()

    def close_runner() -> None:
        raise OSError("close refused")

    class RefusingRunner:
        def __init__(self, runner_id: str) -> None:
            self.runner_id = runner_id

        def close_runner(self) -> None:
            close_runner()

    _compose_with(monkeypatch, RefusingRunner)

    with pytest.raises(ValueError, match="no resume") as failed:
        _start(rig, _RefusingResume(rig.journal))

    assert "close refused" in "".join(failed.value.__notes__)
    assert rig.journal.of("rn_1") == ["child:rn_1"]
    rig.root.close()


def test_failed_starts_do_not_retain_closed_runners(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = host_rig()
    references: list[weakref.ReferenceType[FakeRunner]] = []

    def make_runner(runner_id: str) -> FakeRunner:
        runner = FakeRunner(runner_id, rig.journal)
        references.append(weakref.ref(runner))
        return runner

    _compose_with(monkeypatch, make_runner)
    for _ in range(100):
        with pytest.raises(ValueError, match="no resume"):
            _start(rig, _RefusingResume(rig.journal))

    gc.collect()
    assert all(reference() is None for reference in references)
    rig.root.close()


def test_concurrent_graph_closes_close_once() -> None:
    rig = host_rig()
    runner = FakeRunner("rn_1", rig.journal)
    barrier = threading.Barrier(16)

    def close() -> None:
        barrier.wait(timeout=5)
        rig.root.runners.close_graph(cast("RunnerProcess", runner), None)

    with ThreadPoolExecutor(16) as pool:
        for future in [pool.submit(close) for _ in range(16)]:
            future.result()
    rig.root.runners.close_graph(cast("RunnerProcess", runner), None)
    assert rig.journal.of("rn_1") == ["graph:rn_1"]
    rig.root.close()


@pytest.mark.parametrize("block_child", [False, True])
def test_shutdown_joins_inflight_graph_and_child_closure(block_child: bool) -> None:
    rig = host_rig()
    entered, release = threading.Event(), threading.Event()

    class BlockingRunner(FakeRunner):
        def close_runner(self) -> None:
            if not block_child:
                entered.set()
                assert release.wait(5)
            super().close_runner()

    class BlockingChild:
        def close(self) -> None:
            if block_child:
                entered.set()
                assert release.wait(5)
            rig.journal.note("child:rn_1")

    runner = BlockingRunner("rn_1", rig.journal)
    child = BlockingChild()
    rig.root.runners.place(
        LiveRunner(
            cast("RunnerProcess", runner),
            FakeResume(),
            wired=FakeWiring("rn_1", rig.journal),
            child=cast("OwnedChild", child),
        )
    )
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(rig.root.runners.close_graph, cast("RunnerProcess", runner), cast("OwnedChild", child))
        assert entered.wait(5)
        shutdown = pool.submit(rig.root.close)
        assert not shutdown.done()
        assert "close:host-resource" not in rig.journal.entries
        release.set()
        first.result(timeout=5)
        shutdown.result(timeout=5)
    assert rig.journal.of("rn_1") == ["graph:rn_1", "child:rn_1", "wiring:rn_1"]


class _SlowOpening:
    pass


def test_shutdown_waits_for_an_opening_child_then_closes_it() -> None:
    entered, release = threading.Event(), threading.Event()

    def open_slow() -> _SlowOpening:
        entered.set()
        assert release.wait(5)
        return _SlowOpening()

    def register(registry: RecordingRegistry) -> None:
        registry.factory(open_slow, lifetime=Lifetime.RUNNER)

    rig = host_rig(eager=(RunnerResource, _SlowOpening), extra=register)
    with ThreadPoolExecutor(2) as pool:
        opening = pool.submit(rig.open, "rn_1")
        assert entered.wait(5)
        shutdown = pool.submit(rig.root.close)
        assert not shutdown.done()
        release.set()
        child = opening.result(timeout=5)
        shutdown.result(timeout=5)
    with pytest.raises(ScopeClosed):
        child.resolver.get(_SlowOpening)
    assert rig.journal.of("rn_1") == ["child:rn_1"]


def test_shutdown_waits_for_startup_before_closing_graph(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = host_rig()
    _compose_fake(rig.journal, monkeypatch)
    _no_startup_steps(monkeypatch)
    entered, release, shutting_down = threading.Event(), threading.Event(), threading.Event()

    class SlowStart(_Start):
        def resume(self, runner: RunnerProcess) -> FakeResume:
            entered.set()
            assert release.wait(5)
            return FakeResume()

    def shutdown() -> None:
        shutting_down.set()
        rig.root.close()

    with ThreadPoolExecutor(2) as pool:
        starting = pool.submit(_start, rig, SlowStart(rig.journal))
        assert entered.wait(5)
        closing = pool.submit(shutdown)
        assert shutting_down.wait(5)
        with pytest.raises(TimeoutError):
            closing.result(timeout=0.1)
        assert "graph:rn_1" not in rig.journal.entries
        release.set()
        with pytest.raises(RunnerStartFailed):
            starting.result(timeout=5)
        closing.result(timeout=5)
    assert rig.journal.of("rn_1") == ["graph:rn_1", "child:rn_1"]


def test_prepared_runner_cannot_serve_after_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = host_rig()
    _compose_fake(rig.journal, monkeypatch)
    _no_startup_steps(monkeypatch)
    prepared = start_runner(built_runner("rn_1"), _seams(_Start(rig.journal)), rig.root.runners)
    rig.root.close()
    with pytest.raises(RunnerStartFailed, match="closed"):
        prepared.run()
    assert rig.journal.of("rn_1") == ["graph:rn_1", "child:rn_1"]


def test_shutdown_waits_for_wiring_and_stops_new_drivers() -> None:
    rig = host_rig()
    rig.place("rn_1")
    live = rig.root.runners.get("rn_1")
    assert live is not None
    entered, release, shutting_down = threading.Event(), threading.Event(), threading.Event()

    class SlowWire(_Start):
        def wire(self, runner: RunnerProcess) -> FakeWiring:
            entered.set()
            assert release.wait(5)
            return FakeWiring("rn_1", self.journal)

        def serve(self, runner: RunnerProcess, wired: FakeWiring) -> None:
            self.journal.note("serve:rn_1")

        def drive(self, runner: RunnerProcess, wired: FakeWiring) -> _Drivers:
            self.journal.note("drive:rn_1")
            return _Drivers(self.journal, "rn_1")

    def shutdown() -> None:
        shutting_down.set()
        rig.root.close()

    with ThreadPoolExecutor(2) as pool:
        serving = pool.submit(rig.root.runners.serve, live, _seams(SlowWire(rig.journal)))
        assert entered.wait(5)
        closing = pool.submit(shutdown)
        assert shutting_down.wait(5)
        with pytest.raises(TimeoutError):
            closing.result(timeout=0.1)
        assert "graph:rn_1" not in rig.journal.entries
        release.set()
        serving.result(timeout=5)
        closing.result(timeout=5)
    assert rig.journal.of("rn_1") == [
        "serve:rn_1",
        "drive:rn_1",
        "drivers:rn_1",
        "graph:rn_1",
        "child:rn_1",
        "wiring:rn_1",
    ]


def test_shutdown_waits_for_boot_wiring() -> None:
    rig = host_rig()
    child = rig.open("rn_1")
    graph = cast("RunnerProcess", FakeRunner("rn_1", rig.journal))
    entered, release, shutting_down = threading.Event(), threading.Event(), threading.Event()

    class BootStart(_Start):
        def wire(self, runner: RunnerProcess) -> FakeWiring:
            entered.set()
            assert release.wait(5)
            return FakeWiring("rn_1", self.journal)

    def shutdown() -> None:
        shutting_down.set()
        rig.root.close()

    with ThreadPoolExecutor(2) as pool:
        boot = pool.submit(
            runner_app._serve_at_boot,  # pyright: ignore[reportPrivateUsage]
            cast("HostRunnerSet[Any, Any]", rig.root.runners),
            cast("runner_app.AppRunnerStart", BootStart(rig.journal)),
            graph,
            child,
        )
        assert entered.wait(5)
        closing = pool.submit(shutdown)
        assert shutting_down.wait(5)
        with pytest.raises(TimeoutError):
            closing.result(timeout=0.1)
        assert "child:rn_1" not in rig.journal.entries
        release.set()
        with pytest.raises(RuntimeError, match="closed"):
            boot.result(timeout=5)
        closing.result(timeout=5)
    assert rig.journal.of("rn_1") == ["graph:rn_1", "child:rn_1", "wiring:rn_1"]


@pytest.mark.parametrize("operation", ["abandon", "drain"])
@pytest.mark.parametrize("fail", [False, True])
def test_shutdown_joins_the_whole_retirement(operation: str, fail: bool) -> None:
    rig = host_rig()
    entered, release, shutting_down = threading.Event(), threading.Event(), threading.Event()

    class Drivers:
        def start(self) -> None:
            pass

        def stop(self) -> None:
            entered.set()
            assert release.wait(5)
            rig.journal.note("drivers:rn_1")
            if fail:
                raise OSError("stop failed")

    rig.place("rn_1", Drivers())
    rig.root.owner.resolver.get(HostResource)

    def drop(_runner_id: str) -> None:
        pass

    host = cast("HostProcess", SimpleNamespace(host_stores=SimpleNamespace(hub_tokens=SimpleNamespace(drop=drop))))

    def retire() -> None:
        if operation == "abandon":
            rig.root.runners.abandon("rn_1", _seams(_Start(rig.journal)))
        else:
            drain_runner(host, rig.root.runners, _seams(_Start(rig.journal)), "rn_1")

    def shutdown() -> None:
        shutting_down.set()
        rig.root.close()

    with ThreadPoolExecutor(2) as pool:
        retiring = pool.submit(retire)
        assert entered.wait(5)
        closing = pool.submit(shutdown)
        assert shutting_down.wait(5)
        with pytest.raises(TimeoutError):
            closing.result(timeout=0.1)
        assert "graph:rn_1" not in rig.journal.entries
        assert "close:host-resource" not in rig.journal.entries
        release.set()
        if fail:
            with pytest.raises(OSError, match="stop failed"):
                retiring.result(timeout=5)
        else:
            retiring.result(timeout=5)
        if fail and operation == "drain":
            with pytest.raises(OSError, match="stop failed"):
                closing.result(timeout=5)
        else:
            closing.result(timeout=5)
    assert rig.journal.entries.index("drivers:rn_1") < rig.journal.entries.index("graph:rn_1")
    assert rig.journal.entries.index("graph:rn_1") < rig.journal.entries.index("wiring:rn_1")
    assert rig.journal.entries.index("wiring:rn_1") < rig.journal.entries.index("close:host-resource")


def test_a_started_runner_holds_its_child_and_a_closed_one_refuses_lookups(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = host_rig()
    _compose_fake(rig.journal, monkeypatch)
    _no_startup_steps(monkeypatch)

    _start(rig, _Start(rig.journal))
    live = rig.root.runners.get("rn_1")
    assert live is not None and live.child is not None
    assert live.child.owner == "rn_1"

    rig.root.close()

    with pytest.raises(ScopeClosed):
        live.child.resolver.get(RunnerService)
