"""One reused :class:`DeclaredCommits` across successive ``verify`` calls — memoized confirmations,
converged pointers, and the ``command-failed`` fact a disagreement emits exactly once.

Declarations vary through the real runner store; doubles sit only at the provider and git seams."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.support.declaration_seeds import seed_git_commit_declaration
from tests.support.runner_fakes import (
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    FakeWorktreeGit,
    SqlAlchemyRunnerStore,
    make_context,
    make_store,
)
from tests.support.runner_mint import new_mint
from winter_fleet.foundation.fact_kinds import EVENT_RECORDED
from winter_fleet.foundation.repo_ref import pointer_key
from winter_fleet.runner.environments.workspaces import WorkspaceEntry, WorkspaceRegistry
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.lifecycle.judgement.git_commits import DeclaredCommits

_NOW = datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC)
_ORIGIN = "git@github.com:acme/widget.git"
_ENVS = ("e1", "e2")
_Pointer = tuple[str | None, str | None]


@dataclass
class _Lease:
    store: SqlAlchemyRunnerStore
    git: FakeWorktreeGit
    commits: DeclaredCommits

    def declare(self, env: str, commit: str) -> None:
        seed_git_commit_declaration(
            self.store,
            lease_id="lease_1",
            chunk_id="ch_1",
            node_id="nd_build",
            epoch=1,
            environment_id=env,
            repo="widget",
            branch="feat/x",
            commit=commit,
            declared_at=_NOW,
        )

    def verified(self) -> list[_Pointer]:
        """``(branch, commit)`` of every pointer one ``verify`` returns."""
        return [(a.branch_name, a.commit_hash) for a in self.commits.verify()]

    def reports(self) -> list[dict[str, str]]:
        events = [json.loads(b.payload) for b in self.store.pending_outbound() if b.kind == EVENT_RECORDED]
        assert all(e["kind"] == "command-failed" for e in events)
        return [e["detail"] for e in events]


def _lease(tmp_path: Path) -> _Lease:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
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
    for env in _ENVS:
        store.record_binding(
            chunk_id="ch_1", environment_id=env, workdir=f"/ws/{env}", bound_at=_NOW, workspace_id="ws1"
        )
    git = FakeWorktreeGit()
    ctx = make_context(
        store,
        hub=FakeHub(),
        provider=FakeProvider(
            {env: f"/ws/{env}" for env in _ENVS}, repos={env: [("widget", _ORIGIN)] for env in _ENVS}
        ),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="t", pgid=1), verdict="pass"),
        probe=FakeProbe(),
        worktree_git=git,
    )
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None
    return _Lease(store, git, DeclaredCommits(ctx, lease, store.bindings_for_chunk("ch_1")))


def _disagreement(*members: tuple[str, str]) -> dict[str, str]:
    """The report naming each ``(env, commit)`` in confirmation order."""
    return {
        "command": f"converge commit pointers for repository {pointer_key(_ORIGIN, 'widget')!r}",
        "stderr_tail": "environments declare different pointers: "
        + "; ".join(f"{env!r} -> feat/x@{commit}" for env, commit in members),
    }


@pytest.mark.parametrize(
    ("declarations", "pointers", "reports"),
    [
        pytest.param({"e1": "c1"}, [("feat/x", "c1")], [], id="lone-pointer"),
        pytest.param({"e1": "c1", "e2": "c1"}, [("feat/x", "c1")], [], id="agreeing-pointers"),
        pytest.param(
            {"e1": "c1", "e2": "c2"},
            [("feat/x", "c1"), ("feat/x", "c2")],
            [_disagreement(("e1", "c1"), ("e2", "c2"))],
            id="disagreeing-pointers",
        ),
    ],
)
def test_first_verify_converges_and_reports_only_disagreement(
    tmp_path: Path, declarations: dict[str, str], pointers: list[_Pointer], reports: list[dict[str, str]]
) -> None:
    lease = _lease(tmp_path)
    for env, commit in declarations.items():
        lease.declare(env, commit)

    assert lease.verified() == pointers
    assert lease.reports() == reports
    assert lease.git.verified_calls == [(_ORIGIN, "feat/x", c) for c in declarations.values()]


@pytest.mark.parametrize("declarations", [{"e1": "c1"}, {"e1": "c1", "e2": "c2"}], ids=["agreeing", "disagreeing"])
def test_unchanged_declarations_reverify_to_nothing(tmp_path: Path, declarations: dict[str, str]) -> None:
    lease = _lease(tmp_path)
    for env, commit in declarations.items():
        lease.declare(env, commit)
    lease.verified()
    calls, reports = list(lease.git.verified_calls), lease.reports()

    assert lease.verified() == []
    assert lease.git.verified_calls == calls
    assert lease.reports() == reports


def test_later_disagreement_is_reported_once(tmp_path: Path) -> None:
    lease = _lease(tmp_path)
    lease.declare("e1", "c1")
    assert lease.verified() == [("feat/x", "c1")]

    lease.declare("e2", "c2")
    assert lease.verified() == [("feat/x", "c1"), ("feat/x", "c2")]
    assert lease.verified() == []

    assert lease.reports() == [_disagreement(("e1", "c1"), ("e2", "c2"))]
    assert lease.git.verified_calls == [(_ORIGIN, "feat/x", "c1"), (_ORIGIN, "feat/x", "c2")]


def test_changed_redeclaration_replaces_the_stale_confirmation(tmp_path: Path) -> None:
    lease = _lease(tmp_path)
    lease.declare("e1", "c1")
    lease.declare("e2", "c1")
    assert lease.verified() == [("feat/x", "c1")]

    lease.declare("e1", "c3")
    assert sorted(lease.verified()) == [("feat/x", "c1"), ("feat/x", "c3")]

    assert lease.reports() == [_disagreement(("e2", "c1"), ("e1", "c3"))]
    assert lease.git.verified_calls == [(_ORIGIN, "feat/x", c) for c in ("c1", "c1", "c3")]


def test_later_agreeing_pointer_resubmits_nothing(tmp_path: Path) -> None:
    lease = _lease(tmp_path)
    lease.declare("e1", "c1")
    assert lease.verified() == [("feat/x", "c1")]

    lease.declare("e2", "c1")
    assert lease.verified() == []

    assert lease.reports() == []
    assert lease.git.verified_calls == [(_ORIGIN, "feat/x", "c1"), (_ORIGIN, "feat/x", "c1")]


_ORIGIN_B = "git@github.com:acme/widget-b.git"


def test_each_declaration_is_confirmed_against_the_origin_of_the_workspace_its_environment_is_bound_in(
    tmp_path: Path,
) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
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
    for env, workspace in (("e1", "ws_a"), ("e2", "ws_b")):
        store.record_binding(
            chunk_id="ch_1", environment_id=env, workdir=f"/{workspace}/{env}", bound_at=_NOW, workspace_id=workspace
        )
    git = FakeWorktreeGit()
    ctx = make_context(
        store,
        hub=FakeHub(),
        provider=FakeProvider({}),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="t", pgid=1), verdict="pass"),
        probe=FakeProbe(),
        worktree_git=git,
        workspaces=WorkspaceRegistry(
            [
                WorkspaceEntry(
                    "ws_a", FakeProvider({"e1": "/ws_a/e1"}, repos={"e1": [("widget", _ORIGIN)]}), spawn_root="/a"
                ),
                WorkspaceEntry(
                    "ws_b", FakeProvider({"e2": "/ws_b/e2"}, repos={"e2": [("widget", _ORIGIN_B)]}), spawn_root="/b"
                ),
            ]
        ),
    )
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None
    declared = _Lease(store, git, DeclaredCommits(ctx, lease, store.bindings_for_chunk("ch_1")))
    declared.declare("e1", "c1")
    declared.declare("e2", "c2")

    declared.verified()

    assert sorted(git.verified_calls) == sorted([(_ORIGIN, "feat/x", "c1"), (_ORIGIN_B, "feat/x", "c2")])
