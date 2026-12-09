"""``blizzard runner requeue``.

Driven against a live daemon on a real unix socket: a real server, a real store, and
the CLI wired together through the genuine ``build_hosted_app_over_process`` composition root — so
``RequeueService`` is wired exactly as ``host`` wires it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from blizzard.runner.cli import runner as runner_group
from blizzard.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from blizzard.runner.harness.identity import SessionReference
from blizzard.runner.leases.model import NewLease
from tests.support.runner_cli_home import init_runner_home, registered_store, serve_local_api
from tests.support.runner_fakes import SqlAlchemyRunnerStore
from tests.support.runner_mint import new_mint
from tests.support.takeover_unit import record_takeover_in_unit
from tests.support.worker_http import bind_local_only

pytestmark = pytest.mark.usefixtures("short_host_sockets")

_NOW = datetime(2026, 7, 17, 12, 0, 0, tzinfo=UTC)


def _seed_escalated_chunk(store: SqlAlchemyRunnerStore) -> None:
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    store.record_spawn(
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW)
    store.record_closure(lease_id="lease_1", chunk_id="ch_1", node_id="nd_build", reason="escalated", closed_at=_NOW)


def test_requeue_over_an_escalated_chunk_reports_success(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    store = registered_store(root)
    _seed_escalated_chunk(store)

    with serve_local_api(root):
        result = bind_local_only().runner.invoke(runner_group, ["requeue", "ch_1", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    assert "requeued chunk ch_1" in result.output
    assert "ch_1" in store.pending_requeue_chunk_ids()


def test_requeue_refuses_while_a_takeover_is_open(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    store = registered_store(root)
    _seed_escalated_chunk(store)
    record_takeover_in_unit(
        store,
        takeover_id="tko_1",
        chunk_id="ch_1",
        lease_id=None,
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        workdir="/ws/e1",
        fence_epoch=None,
        opened_at=_NOW,
    )

    with serve_local_api(root):
        result = bind_local_only().runner.invoke(runner_group, ["requeue", "ch_1", "--dir", str(root)])

    assert result.exit_code == 1
    assert "requeue: chunk ch_1 was not requeued: " in result.output
    assert "open takeover" in result.output
    assert store.pending_requeue_chunk_ids() == set()


def test_requeue_refuses_a_chunk_that_is_not_needs_human(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    store = registered_store(root)
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )  # active, never closed — not needs_human

    with serve_local_api(root):
        result = bind_local_only().runner.invoke(runner_group, ["requeue", "ch_1", "--dir", str(root)])

    assert result.exit_code == 1
    assert "requeue: chunk ch_1 was not requeued: " in result.output
    assert "not needs_human" in result.output


def test_requeue_refuses_a_needs_human_chunk_holding_no_environment(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    store = registered_store(root)
    _seed_escalated_chunk(store)
    store.record_release(chunk_id="ch_1", environment_id="e1", released_at=_NOW)

    with serve_local_api(root):
        result = bind_local_only().runner.invoke(runner_group, ["requeue", "ch_1", "--dir", str(root)])

    assert result.exit_code == 1
    assert "requeue: chunk ch_1 was not requeued: " in result.output
    assert "requeue it at the hub" in result.output
