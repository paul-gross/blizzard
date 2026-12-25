"""A commit pointer's repository identity, from the runner's submission through hub delivery — component tier.

Runs the runner's real :class:`DeclaredCommits` over two held environments, records what it submits
as the chunk's ``git_commit`` artifacts in a real hub, and runs the ``deliver`` node's ``land`` against
the in-memory GitHub double, reading what it merged. Doubles sit only at the provider, git, and forge
seams."""

from __future__ import annotations

import itertools
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from tests.support.chunk_units import chunk_unit
from tests.support.declaration_seeds import seed_git_commit_declaration
from tests.support.github_double import GitHubDouble
from tests.support.pin_hub_delivery_world import mint_and_claim, writable
from tests.support.runner_fakes import (
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    FakeWorktreeGit,
    make_context,
    make_store,
)
from tests.support.runner_mint import new_mint
from tests.support.scaffolding import (
    DEFAULT_FIXTURE_REPOSITORIES,
    build_hub,
    hub_store_connections,
    report_lease,
)
from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.hub.domain.artifact.model import StoredArtifact
from winter_fleet.hub.domain.chunk.model import WorkRef, decide_close_enqueue
from winter_fleet.hub.domain.chunk.ports.artifacts import IReadChunkArtifactsRepository
from winter_fleet.hub.domain.chunk.ports.fence import EpochAdmission
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.lifecycle.judgement.git_commits import DeclaredCommits
from winter_fleet.runner.node_steps.submissions import CompletionArtifact

_NOW = datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC)


def _submit(tmp_path: Path, *, origins: dict[str, str], commits: dict[str, str]) -> list[CompletionArtifact]:
    """What the runner submits for two envs each declaring ``widget`` at ``commits[env]``."""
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
    for env in ("e1", "e2"):
        store.record_binding(
            chunk_id="ch_1", environment_id=env, workdir=f"/ws/{env}", bound_at=_NOW, workspace_id="ws1"
        )
        seed_git_commit_declaration(
            store,
            lease_id="lease_1",
            chunk_id="ch_1",
            node_id="nd_build",
            epoch=1,
            environment_id=env,
            repo="widget",
            branch="feat/x",
            commit=commits[env],
            declared_at=_NOW,
        )
    provider = FakeProvider(
        {"e1": "/ws/e1", "e2": "/ws/e2"}, repos={env: [("widget", origins[env])] for env in ("e1", "e2")}
    )
    ctx = make_context(
        store,
        hub=FakeHub(),
        provider=provider,
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="t", pgid=1), verdict="pass"),
        probe=FakeProbe(),
        worktree_git=FakeWorktreeGit(),
    )
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None
    return DeclaredCommits(ctx, lease, store.bindings_for_chunk("ch_1")).verify()


@dataclass(frozen=True)
class _Delivered:
    outcome_choice: str | None


def _deliver(
    tmp_path: Path,
    submitted: list[CompletionArtifact],
    *owners: str,
    forges: tuple[str, ...] = (),
) -> tuple[_Delivered, GitHubDouble, str]:
    """Record ``submitted`` as the chunk's build artifacts, push each one's branch to the double, and run
    ``deliver``: its result, the double, and the chunk."""
    double = GitHubDouble()
    for a in submitted:
        assert a.forge is not None and a.branch_name is not None and a.commit_hash is not None
        owner = a.forge.removesuffix(".git").replace(":", "/").split("/")[-2]
        double.repo(f"{owner}/{a.repo}").heads[a.branch_name] = a.commit_hash
    (tmp_path / "hub").mkdir()
    hub = build_hub(
        tmp_path / "hub",
        forges=double.forges,
        repositories=[
            replace(DEFAULT_FIXTURE_REPOSITORIES[0], owner=owner, api_base=forge)
            for owner, forge in itertools.product(owners, forges or ("https://api.github.com",))
        ],
    )
    chunk_id, nodes = mint_and_claim(hub)
    rows = [
        StoredArtifact(
            kind=ArtifactKind.GIT_COMMIT,
            name=a.name,
            data=f"{a.branch_name}:{a.commit_hash}",
            repo=a.repo,
            forge=a.forge,
            artifact_id=Id.mint(IdPrefix.ARTIFACT, hub.clock).value,
            chunk_id=chunk_id,
            node_id=nodes["build"],
            node_name="build",
            epoch=1,
        )
        for a in submitted
    ]
    with chunk_unit(hub_store_connections(hub.engine), [chunk_id]) as tx:
        writable(hub).record_transition(
            transition_id="tr_seed_deliver",
            chunk_id=chunk_id,
            from_node_id=None,
            to_node_id=nodes["deliver"],
            choice_name=None,
            epoch=1,
            runner_id="r1",
            at=hub.clock.now(),
            artifacts=rows,
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            close_decision=decide_close_enqueue([WorkRef("default", "1")], lambda _: True),
            transaction=tx,
            starts_next=False,
        )
    report_lease(hub, chunk_id, epoch=1, seq=1)
    result = _Delivered(hub.turn_outcome(chunk_id))
    log = next(
        (
            a.data
            for a in hub.default_adapter(IReadChunkArtifactsRepository).load_artifacts(chunk_id)
            if a.name.startswith("hub-log.repository")
        ),
        "",
    )
    return result, double, log


def test_two_envs_on_one_origin_deliver_one_entry(tmp_path: Path) -> None:
    submitted = _submit(
        tmp_path,
        origins={"e1": "git@github.com:acme/widget.git", "e2": "https://github.com/acme/widget"},
        commits={"e1": "a" * 40, "e2": "a" * 40},
    )

    result, double, _ = _deliver(tmp_path, submitted, "acme")

    assert result.outcome_choice == "landed"
    assert [(repo, args["head"]) for repo, args in double.named("open_change")] == [("acme/widget", "feat/x")]
    assert [(repo, args["expected_head"]) for repo, args in double.named("merge")] == [("acme/widget", "a" * 40)]


def test_one_name_at_two_owners_lands_each_entry_on_its_own_record(tmp_path: Path) -> None:
    submitted = _submit(
        tmp_path,
        origins={"e1": "https://github.com/owner-a/widget", "e2": "https://github.com/owner-b/widget"},
        commits={"e1": "a" * 40, "e2": "b" * 40},
    )

    result, double, _ = _deliver(tmp_path, submitted, "owner-a", "owner-b")

    assert result.outcome_choice == "landed"
    assert sorted((repo, args["expected_head"]) for repo, args in double.named("merge")) == [
        ("owner-a/widget", "a" * 40),
        ("owner-b/widget", "b" * 40),
    ]


def test_one_owner_and_name_on_two_forge_hosts_reaches_the_hub_as_two_records_land_refuses(tmp_path: Path) -> None:
    submitted = _submit(
        tmp_path,
        origins={"e1": "https://github.com/acme/widget", "e2": "https://git.example.test/acme/widget"},
        commits={"e1": "a" * 40, "e2": "b" * 40},
    )

    assert len(submitted) == 2, "the runner keeps one name on two hosts as two pointers"
    result, double, log = _deliver(
        tmp_path, submitted, "acme", forges=("https://api.github.com", "https://git.example.test")
    )

    # Both pointers resolved, each to its own host's record — so one marker name stands for two records,
    # which `land` refuses before its pass rather than land either.
    assert result.outcome_choice == "failure"
    assert "resolves to two repository records" in log
    assert "(https://api.github.com)" in log and "(https://git.example.test)" in log
    assert double.calls == []
