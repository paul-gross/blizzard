"""The OpenCode 2 driver core: binding by service identity, settling a session tree by polling, recognizing a restart
by a changed identity rather than an outage, and interrupting a tree children first."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

import pytest

from tests.support.opencode_v2_fakes import REGISTRATION, FakeService, FakeTransport
from winter_fleet.foundation.clock import ManualMonotonicClock
from winter_fleet.runner.harness.opencode_v2.client import SessionCreate
from winter_fleet.runner.harness.opencode_v2.driver import (
    DriverCore,
    ServiceIdentity,
    ServiceIdentityError,
    ServiceNotRegisteredError,
    ServiceRestartedError,
    TurnTimeoutError,
    bind_service,
)
from winter_fleet.runner.harness.opencode_v2.registration import RegistrationError, ServiceRegistration


@dataclass
class Clock(ManualMonotonicClock):
    """A manual clock that also lets a test change the world after each delay the core takes."""

    after_sleep: Callable[[], None] = lambda: None

    def sleep(self, seconds: float) -> None:
        super().sleep(seconds)
        self.after_sleep()


@dataclass
class Machine:
    """What is registered and what answers, both swappable mid-test as a restart swaps them."""

    registration: ServiceRegistration | None
    transport: FakeTransport

    def source(self) -> ServiceRegistration | None:
        return self.registration

    def restart(self) -> FakeService:
        assert self.transport.service is not None
        new = FakeService(pid=200, running=set(self.transport.service.running))
        self.transport.service = new
        self.registration = replace(REGISTRATION, id="svc-2", pid=200)
        return new


def _core(service: FakeService, clock: Clock | None = None) -> tuple[DriverCore, Machine, Clock]:
    machine = Machine(REGISTRATION, FakeTransport(service))
    clock = clock or Clock()
    core = DriverCore(
        machine.source,
        machine.transport,
        monotonic_clock=clock,
        poll_seconds=1.0,
        reach_bound_seconds=5.0,
    )
    return core, machine, clock


def test_binding_records_the_registered_identity() -> None:
    _, identity = bind_service(lambda: REGISTRATION, FakeTransport(FakeService()))
    assert identity == ServiceIdentity("svc-1", 100, "2.1.4")


def test_binding_refuses_when_nothing_is_registered() -> None:
    with pytest.raises(ServiceNotRegisteredError):
        bind_service(lambda: None, FakeTransport(FakeService()))


@pytest.mark.parametrize("answering", [FakeService(pid=999), FakeService(version="2.2.0")])
def test_binding_refuses_a_service_that_is_not_the_registered_one(answering: FakeService) -> None:
    with pytest.raises(ServiceIdentityError):
        bind_service(lambda: REGISTRATION, FakeTransport(answering))


def test_open_session_creates_then_sets_the_environment() -> None:
    service = FakeService()
    service.routes[("POST", "/api/session")] = lambda _request: (200, {"data": {"id": "ses_a"}})
    service.routes[("PUT", "/api/session/ses_a/environment")] = lambda _request: (200, None)
    core, machine, _ = _core(service)
    core.open_session(SessionCreate(id="ses_a", directory="/w", metadata={}), {"K": "v"})
    assert [(r.method, r.url.rsplit(":49374", 1)[1]) for r in machine.transport.requests[-2:]] == [
        ("POST", "/api/session"),
        ("PUT", "/api/session/ses_a/environment"),
    ]


def test_the_tree_lists_parents_before_children() -> None:
    core, _, _ = _core(FakeService(children={"ses_r": ["ses_c1", "ses_c2"], "ses_c1": ["ses_g"]}))
    assert core.tree("ses_r") == ("ses_r", "ses_c1", "ses_c2", "ses_g")


def test_a_tree_is_not_settled_while_a_descendant_runs_or_the_inbox_holds_a_wake() -> None:
    service = FakeService(children={"ses_r": ["ses_c"]}, running={"ses_c"})
    core, _, _ = _core(service)
    assert not core.tree_state("ses_r").settled()
    service.running.clear()
    service.inbox["ses_r"] = 1
    assert not core.tree_state("ses_r").settled()
    service.inbox.clear()
    assert core.tree_state("ses_r").settled()


def test_await_settled_polls_until_the_tree_settles() -> None:
    service = FakeService(running={"ses_r"})
    clock = Clock()
    core, _, _ = _core(service, clock)

    def settle_after_three() -> None:
        if clock.reading >= 3:
            service.running.clear()

    clock.after_sleep = settle_after_three
    state = core.await_settled("ses_r", timeout_seconds=60)
    assert state.settled() and clock.delays == [1.0, 1.0, 1.0]


def test_await_settled_times_out() -> None:
    core, _, clock = _core(FakeService(running={"ses_r"}))
    with pytest.raises(TurnTimeoutError):
        core.await_settled("ses_r", timeout_seconds=3)
    assert clock.delays == [1.0, 1.0, 1.0] and clock.reading == 3


def test_a_restart_between_polls_is_recognized_by_identity_and_the_resumed_tree_is_interrupted() -> None:
    service = FakeService(running={"ses_r", "ses_c"}, children={"ses_r": ["ses_c"]})
    core, machine, _ = _core(service)
    new = machine.restart()
    new.children = {"ses_r": ["ses_c"]}
    with pytest.raises(ServiceRestartedError, match="restarted"):
        core.await_settled("ses_r", timeout_seconds=60)
    assert new.interrupted == ["ses_c", "ses_r"]
    assert service.interrupted == []


def test_a_brief_outage_of_the_same_service_does_not_fail_the_turn() -> None:
    service = FakeService(running={"ses_r"})
    core, machine, clock = _core(service)
    machine.transport.service = None
    core.check_service("ses_r")
    clock.advance(2)
    machine.transport.service = service
    core.check_service("ses_r")
    service.running.clear()
    assert core.await_settled("ses_r", timeout_seconds=10).settled()


def test_await_settled_rides_out_a_brief_outage_of_the_same_service() -> None:
    service = FakeService(running={"ses_r"})
    core, machine, clock = _core(service)
    machine.transport.service = None
    polls: list[float] = []

    def back_after_two_polls() -> None:
        polls.append(clock.reading)
        if len(polls) == 2:
            machine.transport.service = service
            service.running.clear()

    clock.after_sleep = back_after_two_polls
    assert core.await_settled("ses_r", timeout_seconds=60).settled()
    assert len(polls) == 2


def test_a_service_unreachable_past_the_bound_fails_the_turn() -> None:
    core, machine, clock = _core(FakeService(running={"ses_r"}))
    machine.transport.service = None
    core.check_service("ses_r")
    clock.advance(4.5)
    assert core.check_service("ses_r") is False
    clock.advance(0.5)
    with pytest.raises(ServiceRestartedError, match="stopped answering"):
        core.check_service("ses_r")
    assert clock.reading == 5 + 30 and sum(clock.delays) == 30


def test_a_service_that_returns_within_the_grace_after_the_bound_has_the_tree_interrupted() -> None:
    """A service gone past the bound still fails the turn, but one that comes back within the grace resumed the turn
    by itself, so it is stopped before the driver gives up."""
    core, machine, clock = _core(FakeService(running={"ses_r"}))
    machine.transport.service = None
    core.check_service("ses_r")
    clock.advance(5)
    returned = FakeService(pid=200, running={"ses_r"})

    def back_on_the_next_poll() -> None:
        machine.transport.service = returned
        machine.registration = replace(REGISTRATION, id="svc-2", pid=200)

    clock.after_sleep = back_on_the_next_poll
    with pytest.raises(ServiceRestartedError, match="stopped answering"):
        core.check_service("ses_r")
    assert returned.interrupted == ["ses_r"] and clock.delays == [1.0]


def test_a_malformed_registration_reads_as_no_service_answering() -> None:
    core, _, _ = _core(FakeService())

    def unreadable() -> ServiceRegistration | None:
        raise RegistrationError("the OpenCode service registration is not JSON")

    core._source = unreadable  # pyright: ignore[reportPrivateUsage]  # a registration read mid-rewrite
    assert core.current_identity() is None


def test_interrupt_tree_stops_running_descendants_deepest_first_then_the_root() -> None:
    service = FakeService(
        children={"ses_r": ["ses_c1", "ses_c2"], "ses_c1": ["ses_g"]}, running={"ses_r", "ses_c1", "ses_g"}
    )
    core, _, _ = _core(service)
    assert core.interrupt_tree("ses_r") == ("ses_g", "ses_c1", "ses_r")
    assert service.interrupted == ["ses_g", "ses_c1", "ses_r"]
