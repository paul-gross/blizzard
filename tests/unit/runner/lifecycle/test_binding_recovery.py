from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock, patch

import pytest

from tests.support.fake_runner_transactions import FakeRunnerTransactions
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.runner.environments.recovery import BindingRecovery
from winter_fleet.runner.environments.repository import EnvBinding, HostEnvBinding, IdentifiedBinding
from winter_fleet.runner.hub.chunk_status_cache import MissingChunkCursor
from winter_fleet.runner.hub.client import HubClientError
from winter_fleet.runner.leases.chunk_hold import ChunkHoldFacts
from winter_fleet.runner.leases.model import Lease
from winter_fleet.runner.lifecycle.binding_recovery import (
    BindingRecoverySweep,
    MismatchContext,
    RecoveryContext,
    mismatched_active_chunks,
)
from winter_fleet.runner.lifecycle.recovery_decisions import mismatch_held, recovery_candidate, unspawned_release_safe
from winter_fleet.runner.node_steps.chunk_state import ChunkState
from winter_fleet.runner.transactions import runner_lock


@pytest.mark.parametrize(
    ("pid", "confirmed_missing", "expected"),
    [(None, False, True), (None, True, False), (123, False, False), (123, True, False)],
)
def test_missing_view_mismatch_verdict(pid: int | None, confirmed_missing: bool, expected: bool) -> None:
    lease = Lease("old", "c", "g", "n", "node", 1, 2, datetime(2026, 1, 1, tzinfo=UTC), pid=pid)
    assert mismatch_held(lease, "runner", [], None, confirmed_missing=confirmed_missing) is expected


def test_recovery_decisions_use_route_and_binding_values() -> None:
    at = datetime(2026, 1, 1, tzinfo=UTC)
    lease = Lease("old", "c", "g", "n", "node", 1, 2, at)
    binding = EnvBinding("c", "old-env", "/old", at, "workspace")
    identified = (IdentifiedBinding(42, binding),)
    view = ChunkState(
        chunk_id="c",
        status=ChunkStatus.RUNNING,
        route_runner_id="runner",
        route_id="route",
        route_workspace_id="workspace",
        route_environment_ids=["new-env"],
        latest_epoch=4,
    )
    assert recovery_candidate(lease, "runner", identified, view) == BindingRecovery(
        "c", "old", "route", 4, "workspace", ("new-env",), (42,)
    )
    assert mismatch_held(lease, "runner", [binding], view, confirmed_missing=False)
    assert recovery_candidate(lease, "runner", identified, replace(view, route_environment_ids=["old-env"])) is None
    other = replace(view, route_runner_id="other")
    assert unspawned_release_safe(other, "runner", [binding])
    assert not unspawned_release_safe(replace(other, route_environment_ids=["old-env"]), "runner", [binding])
    assert not unspawned_release_safe(replace(other, route_environment_ids=None), "runner", [binding])


@pytest.mark.parametrize(
    ("change", "process_fields", "parked", "expected"),
    [
        ({}, {}, False, True),
        ({"status": ChunkStatus.READY}, {}, False, False),
        ({"route_runner_id": "other"}, {}, False, False),
        ({"route_id": None}, {}, False, False),
        ({"route_workspace_id": None}, {}, False, False),
        ({"route_environment_ids": None}, {}, False, False),
        ({"latest_epoch": None}, {}, False, False),
        ({"route_environment_ids": ["old-env"]}, {}, False, False),
        ({"route_environment_ids": []}, {}, False, True),
        ({}, {}, True, False),
        ({}, {"pid": 123}, False, False),
        ({}, {"pid": 123, "process_start_time": "start", "pgid": 123}, False, True),
    ],
)
def test_sweep_records_only_identifiable_mismatched_routes(
    change: dict[str, object], process_fields: dict[str, object], parked: bool, expected: bool
) -> None:
    at = datetime(2026, 1, 1, tzinfo=UTC)
    lease = replace(Lease("old", "c", "g", "n", "node", 1, 2, at), **process_fields)
    binding = IdentifiedBinding(42, EnvBinding("c", "old-env", "/old", at, "workspace"))
    view = replace(
        ChunkState(
            chunk_id="c",
            status=ChunkStatus.RUNNING,
            route_runner_id="runner",
            route_id="new-route",
            route_workspace_id="workspace",
            route_environment_ids=["new-env"],
            latest_epoch=4,
        ),
        **change,
    )

    journal = SimpleNamespace(
        pending_binding_recoveries=Mock(return_value=[]),
        pending_binding_releases=Mock(return_value=[]),
        record_binding_recovery=Mock(),
    )
    takeover = SimpleNamespace(
        open_takeover_chunk_ids=Mock(return_value=set()),
        hold_facts=Mock(
            return_value=ChunkHoldFacts(
                takeover_open=False,
                recovery_pending=False,
                active_lease=lease,
                requeue_pending=False,
                escalation_lease_ids=frozenset(),
                binding_held=True,
                ask_unparked=False,
                shell_quarantined=False,
            )
        ),
    )
    transactions = FakeRunnerTransactions(runner_id="runner")
    stores = SimpleNamespace(
        transactions=transactions,
        binding_recovery=journal,
        asks=SimpleNamespace(
            parked_lease_ids=Mock(return_value={"old"} if parked else set()), open_asks=Mock(return_value=[])
        ),
        outbound=SimpleNamespace(pending_submission_lease_ids=Mock(return_value=set())),
        elicitations=SimpleNamespace(in_flight_elicitations_by_lease=Mock(return_value={})),
        takeover=takeover,
        escalations=SimpleNamespace(open_escalation_chunk_ids=Mock(return_value=set())),
        lease_record=SimpleNamespace(
            list_active_leases=Mock(return_value=[lease]),
            active_lease_for_chunk=Mock(return_value=lease),
            shell_attempts=Mock(return_value={}),
        ),
        environments=SimpleNamespace(
            identified_held_bindings_for=Mock(return_value={"c": (binding,)}),
            identified_held_bindings=Mock(return_value=(binding,)),
        ),
    )
    ctx = SimpleNamespace(
        identity=object(),
        stores=stores,
        hub=SimpleNamespace(chunk_statuses=Mock(side_effect=[{"c": view}, HubClientError("unavailable")])),
        clock=SimpleNamespace(now=Mock(return_value=at)),
        process=SimpleNamespace(is_alive=Mock(return_value=False), group_alive=Mock(return_value=False)),
    )
    with patch("winter_fleet.runner.lifecycle.binding_recovery.registered_runner_id", return_value="runner"):
        BindingRecoverySweep(cast(RecoveryContext, ctx)).run()

    if expected:
        item = journal.record_binding_recovery.call_args.args[0]
        assert (item.lease_id, item.route_id, item.epoch, item.binding_ids) == ("old", "new-route", 4, (42,))
    else:
        journal.record_binding_recovery.assert_not_called()
    assert all(keys == [runner_lock("runner")] for keys in transactions.locked_keys)


def test_candidate_captures_newer_route_epoch_not_old_lease_epoch() -> None:
    lease = Lease(
        lease_id="old",
        chunk_id="c",
        graph_id="g",
        node_id="n",
        node_name="node",
        epoch=1,
        retries_max=2,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    binding = EnvBinding("c", "old-env", "/old", datetime(2026, 1, 1, tzinfo=UTC), "workspace")
    view = ChunkState(
        chunk_id="c",
        status=ChunkStatus.RUNNING,
        route_runner_id="runner",
        route_id="new-route",
        route_workspace_id="workspace",
        route_environment_ids=["new-env"],
        latest_epoch=4,
    )
    envs = SimpleNamespace(identified_held_bindings=Mock(return_value=[IdentifiedBinding(42, binding)]))
    ctx = SimpleNamespace(
        stores=SimpleNamespace(environments=envs),
        hub=SimpleNamespace(chunk_statuses=Mock(return_value={"c": view})),
        clock=SimpleNamespace(now=Mock(return_value=lease.created_at)),
    )
    candidate = BindingRecoverySweep(cast(RecoveryContext, ctx))._candidate(  # pyright: ignore[reportPrivateUsage]
        lease, "runner", (IdentifiedBinding(42, binding),), view
    )
    assert candidate is not None
    assert candidate.epoch == 4
    assert candidate.lease_id == "old"
    assert candidate.route_id == "new-route"
    assert candidate.binding_ids == (42,)


def test_live_mismatched_lease_is_held_even_without_recovery_intent() -> None:
    at = datetime(2026, 1, 1, tzinfo=UTC)
    lease = Lease("old", "c", "g", "n", "node", 1, 2, at, pid=123, process_start_time="start", pgid=123)
    binding = EnvBinding("c", "old-env", "/old", at, "workspace")
    view = ChunkState(
        chunk_id="c",
        status=ChunkStatus.RUNNING,
        route_runner_id="runner",
        route_id="route",
        route_workspace_id="workspace",
        route_environment_ids=["new-env"],
    )
    ctx = SimpleNamespace(
        identity=object(),
        missing_chunk_cursor=MissingChunkCursor(),
        stores=SimpleNamespace(
            lease_record=SimpleNamespace(list_active_leases=Mock(return_value=[lease])),
            environments=SimpleNamespace(held_bindings=Mock(return_value=[binding])),
        ),
        hub=SimpleNamespace(chunk_statuses=Mock(return_value={"c": view})),
    )
    with patch("winter_fleet.runner.lifecycle.binding_recovery.registered_runner_id", return_value="runner"):
        assert mismatched_active_chunks(cast(MismatchContext, ctx)) == {"c"}


def test_mismatch_scan_batches_hub_read() -> None:
    at = datetime(2026, 1, 1, tzinfo=UTC)
    leases = [Lease(str(i), str(i), "g", "n", "node", 1, 2, at) for i in range(20)]
    hub = SimpleNamespace(chunk_statuses=Mock(return_value={}), chunk_definitively_missing=Mock(return_value=False))
    ctx = SimpleNamespace(
        identity=object(),
        hub=hub,
        missing_chunk_cursor=MissingChunkCursor(),
        stores=SimpleNamespace(
            lease_record=SimpleNamespace(list_active_leases=Mock(return_value=leases)),
            environments=SimpleNamespace(held_bindings=Mock(return_value=[])),
        ),
    )
    with patch("winter_fleet.runner.lifecycle.binding_recovery.registered_runner_id", return_value="runner"):
        assert mismatched_active_chunks(cast(MismatchContext, ctx)) == {str(i) for i in range(20)}
    hub.chunk_statuses.assert_called_once_with([str(i) for i in range(20)])
    hub.chunk_definitively_missing.assert_called_once()
    hub.chunk_definitively_missing.reset_mock()
    hub.chunk_definitively_missing.side_effect = HubClientError("indeterminate")
    with patch("winter_fleet.runner.lifecycle.binding_recovery.registered_runner_id", return_value="runner"):
        assert mismatched_active_chunks(cast(MismatchContext, ctx)) == {str(i) for i in range(20)}
    hub.chunk_definitively_missing.assert_called_once()
    hub.chunk_definitively_missing.reset_mock()

    def definitively_missing(chunk: str) -> bool:
        return chunk == "1"

    hub.chunk_definitively_missing.side_effect = definitively_missing
    with patch("winter_fleet.runner.lifecycle.binding_recovery.registered_runner_id", return_value="runner"):
        for _ in range(20):
            held = mismatched_active_chunks(cast(MismatchContext, ctx))
            if "1" not in held:
                break
        else:
            pytest.fail("round-robin confirmation starved the definitive 404")
    assert hub.chunk_definitively_missing.call_count <= 20


@pytest.mark.parametrize("definitive", [False, True])
def test_missing_batch_entry_needs_scoped_confirmation(definitive: bool) -> None:
    intent = BindingRecovery("c", "old", "route", 4, "workspace", ("env",), (42,))
    stores = SimpleNamespace(
        lease_record=SimpleNamespace(
            active_lease_for_chunk=Mock(return_value=None), closure_reason=Mock(return_value="released")
        ),
        environments=SimpleNamespace(held_binding_ids=Mock(return_value=(42,))),
        takeover=SimpleNamespace(open_takeover_chunk_ids=Mock(return_value=set())),
    )
    ctx = SimpleNamespace(
        stores=stores,
        hub=SimpleNamespace(
            chunk_statuses=Mock(return_value={}), chunk_definitively_missing=Mock(return_value=definitive)
        ),
        chunk_views=SimpleNamespace(invalidate=Mock()),
    )
    with patch.object(BindingRecoverySweep, "_cleanup") as cleanup:
        BindingRecoverySweep(cast(RecoveryContext, ctx))._replay(intent, "runner")  # pyright: ignore[reportPrivateUsage]
    assert cleanup.called is definitive


def test_active_release_refusal_completes_only_the_observed_intent() -> None:
    at = datetime(2026, 1, 1, tzinfo=UTC)
    intent = BindingRecovery("c", "old", "route", 4, "workspace", ("env",), (42,), "attempt")
    view = ChunkState(chunk_id="c", status=ChunkStatus.RUNNING, route_runner_id="runner", route_id="route")
    journal = SimpleNamespace(complete_binding_recovery=Mock())
    ctx = SimpleNamespace(
        stores=SimpleNamespace(
            lease_record=SimpleNamespace(
                active_lease_for_chunk=Mock(return_value=None), closure_reason=Mock(return_value="released")
            ),
            environments=SimpleNamespace(held_binding_ids=Mock(return_value=(42,))),
            binding_recovery=journal,
            takeover=SimpleNamespace(open_takeover_chunk_ids=Mock(return_value=set())),
        ),
        hub=SimpleNamespace(
            chunk_statuses=Mock(return_value={"c": view}), release_active_dormant=Mock(return_value=False)
        ),
        clock=SimpleNamespace(now=Mock(return_value=at)),
    )
    BindingRecoverySweep(cast(RecoveryContext, ctx))._replay(intent, "runner")  # pyright: ignore[reportPrivateUsage]
    journal.complete_binding_recovery.assert_called_once_with(
        chunk_id="c", lease_id="old", route_id="route", attempt_id="attempt", completed_at=at
    )


def test_cleanup_holds_when_another_runner_holds_same_chunk_and_environment() -> None:
    binding = EnvBinding("c", "env", "/old", datetime(2026, 1, 1, tzinfo=UTC), "workspace")
    intent = BindingRecovery("c", "old", "route", 4, "workspace", ("other",), (42,))

    @contextmanager
    def lock(_workspace: str):
        yield True

    provider = Mock()
    stores = SimpleNamespace(
        environments=SimpleNamespace(identified_held_bindings=Mock(return_value=[IdentifiedBinding(42, binding)]))
    )
    audit = SimpleNamespace(
        held_workspace_bindings_with_runner=Mock(
            return_value=[HostEnvBinding("runner", binding), HostEnvBinding("other", binding)]
        )
    )
    ctx = SimpleNamespace(
        stores=stores,
        identity=object(),
        host_stores=SimpleNamespace(runner_audit=audit),
        workspaces=SimpleNamespace(try_acquisition_lock=lock, provider=Mock(return_value=provider)),
        hub=SimpleNamespace(
            chunk_statuses=Mock(return_value={"c": ChunkState(chunk_id="c", status=ChunkStatus.READY)})
        ),
    )
    with patch("winter_fleet.runner.lifecycle.binding_recovery.registered_runner_id", return_value="runner"):
        BindingRecoverySweep(cast(RecoveryContext, ctx))._cleanup(intent)  # pyright: ignore[reportPrivateUsage]
    provider.release.assert_not_called()


@pytest.mark.parametrize("handoff", [False, True])
def test_cleanup_uses_attempt_closure_to_close_invocation_boundaries(handoff: bool) -> None:
    at = datetime(2026, 1, 1, tzinfo=UTC)
    binding = EnvBinding("c", "env", "/old", at, "workspace")
    intent = BindingRecovery("c", "old", "route", 4, "workspace", ("other",), (42,))
    lease = Lease("old", "c", "g", "n", "node", 1, 2, at, pid=123, process_start_time="start", pgid=123)

    @contextmanager
    def lock(_workspace: str):
        yield True

    provider = Mock()
    stores = SimpleNamespace(
        environments=SimpleNamespace(
            identified_held_bindings=Mock(return_value=[IdentifiedBinding(42, binding)]),
            record_release=Mock(),
        ),
        lease_record=SimpleNamespace(active_lease_for_chunk=Mock(return_value=lease)),
        binding_recovery=SimpleNamespace(complete_binding_recovery=Mock()),
    )
    view = (
        ChunkState(
            chunk_id="c",
            status=ChunkStatus.RUNNING,
            route_id="new-route",
            route_runner_id="runner",
            route_workspace_id="workspace",
            route_environment_ids=["env"],
        )
        if handoff
        else ChunkState(chunk_id="c", status=ChunkStatus.READY)
    )
    ctx = SimpleNamespace(
        stores=stores,
        identity=object(),
        host_stores=SimpleNamespace(
            runner_audit=SimpleNamespace(
                held_workspace_bindings_with_runner=Mock(return_value=[HostEnvBinding("runner", binding)])
            )
        ),
        workspaces=SimpleNamespace(try_acquisition_lock=lock, provider=Mock(return_value=provider)),
        hub=SimpleNamespace(chunk_statuses=Mock(return_value={"c": view})),
        process=SimpleNamespace(is_alive=Mock(return_value=False), group_alive=Mock(return_value=False)),
        clock=SimpleNamespace(now=Mock(return_value=at)),
        env_release=SimpleNamespace(events=None),
    )
    with (
        patch("winter_fleet.runner.lifecycle.binding_recovery.registered_runner_id", return_value="runner"),
        patch("winter_fleet.runner.lifecycle.binding_recovery.Attempt") as attempt,
    ):
        BindingRecoverySweep(cast(RecoveryContext, ctx))._cleanup(intent)  # pyright: ignore[reportPrivateUsage]
    attempt.return_value.close.assert_called_once_with("released", at)
    stores.binding_recovery.complete_binding_recovery.assert_called_once()
    assert provider.release.called is not handoff
