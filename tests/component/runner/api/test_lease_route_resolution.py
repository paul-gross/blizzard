"""The lease and transcript routes over their declared services: two runners on one app kept apart while sharing the
host's records, each runner stamping its own identity, request validation answering before authorization, and each
absent store or service refused by its own name, in order."""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient

from blizzard.foundation.artifacts import ArtifactKind
from blizzard.foundation.clock import FixedClock, SystemMonotonicClock
from blizzard.foundation.tokens import TokenHash
from blizzard.runner.api.wiring import ServedRunner
from blizzard.runner.app import runner_seams
from blizzard.runner.composition import runner_lease_service
from blizzard.runner.config import RunnerConfig
from blizzard.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from blizzard.runner.harness.identity import SessionReference
from blizzard.runner.hub.identity import RunnerIdentity, RunnerIdentityHolder
from blizzard.runner.leases.model import NewLease
from blizzard.runner.lifecycle.artifacts import PinnedGraphArtifact
from blizzard.runner.operator.attachments import AttachmentService
from blizzard.runner.process.internal.linux_process_probe import LinuxProcessProbe
from blizzard.runner.route_paths import runner_prefix
from blizzard.runner.transcripts.archived_repository import ArchivedTranscript
from blizzard.runner.transcripts.repository import Transcript
from blizzard.runner.transcripts.service import TranscriptService
from tests.support.child_launch import CHILDREN
from tests.support.config_inputs import create_runner_app
from tests.support.runner_client import runner_client
from tests.support.runner_fakes import (
    FakeArtifactChecker,
    FakeProvider,
    SqlAlchemyRunnerStore,
    StaticTranscriptRepositoryResolver,
    make_host_stores,
    make_store,
    make_stores,
    no_retry_clock,
    single_workspace,
)
from tests.support.runner_mint import new_mint

_NOW = datetime(2026, 7, 19, 12, 0, 0, tzinfo=UTC)
_RUNNERS = ("rn_a", "rn_b")


class _NoTranscripts:
    def read_turns(self, session_id: str, *, spawn_cwd: str | None, since: str | None = None) -> Transcript:
        return Transcript(session_id=session_id, available=False, reason="not_found", turns=[], truncated=False)


class _NoArchive:
    def read_turns(self, *, chunk_id: str, node_id: str, epoch: int) -> ArchivedTranscript:
        raise AssertionError("no archived read is expected")


def _transcripts(store: SqlAlchemyRunnerStore) -> TranscriptService:
    return TranscriptService(
        leases=store,
        transcript_ledger=store,
        environments=store,
        transcripts=StaticTranscriptRepositoryResolver(_NoTranscripts()),
        archived=_NoArchive(),
        workspaces=single_workspace(FakeProvider({})),
    )


def _token(runner_id: str) -> dict[str, str]:
    return {"X-Blizzard-Lease-Token": f"token-{runner_id}"}


def _mint(store: SqlAlchemyRunnerStore, runner_id: str) -> None:
    lease_id = f"lease_{runner_id}"
    store.record_mint(
        new_mint(
            NewLease(
                lease_id=lease_id,
                chunk_id=f"ch_{runner_id}",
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
        lease_id,
        pid=1,
        process_start_time="1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, f"sess-{runner_id}"),
        spawned_at=_NOW,
    )
    store.record_lease_token(lease_id, TokenHash(f"token-{runner_id}").hex, _NOW)


class _Served:
    def __init__(self, client: TestClient, forwarded: list[str]) -> None:
        self.client = client
        self.forwarded = forwarded

    def get(self, runner_id: str, path: str, **kwargs: Any) -> httpx2.Response:
        return self.client.get(runner_prefix(runner_id) + "/api" + path, **kwargs)

    def post(self, runner_id: str, path: str, **kwargs: Any) -> httpx2.Response:
        return self.client.post(runner_prefix(runner_id) + "/api" + path, **kwargs)


@pytest.fixture
def served(tmp_path: Path) -> Generator[_Served]:
    """An app serving two runners over one database, each holding one lease of its own, beside one host store."""
    db_url = f"sqlite:///{tmp_path / 'runner.db'}"
    forwarded: list[str] = []

    def hub(request: httpx2.Request) -> httpx2.Response:
        forwarded.append(str(request.url))
        return httpx2.Response(200, json={"decisions": []})

    clock = FixedClock(_NOW)
    seams: list[ServedRunner] = []
    for runner_id in _RUNNERS:
        store = make_store(db_url, runner_id)
        _mint(store, runner_id)
        stores = make_stores(store)
        seams.append(
            runner_seams(
                RunnerConfig(root=tmp_path, db_url=db_url, runner_id=runner_id, hub_url=f"http://{runner_id}.local"),
                clock=clock,
                monotonic_clock=SystemMonotonicClock(),
                process=LinuxProcessProbe(),
                children=CHILDREN,
                runner_stores=stores,
                leases=runner_lease_service(
                    clock,
                    LinuxProcessProbe(),
                    stores.lease_record,
                    stores.liveness,
                    stores.asks,
                    stores.environments,
                    stores.overload,
                    stores.elicitations,
                    stores.git_commit_declarations,
                    stores.takeover,
                    stores.escalations,
                ),
                transcripts=_transcripts(store),
                attachments=AttachmentService(store, clock, store, store, stage_check=FakeArtifactChecker()),
                hub_proxy_client=httpx2.Client(transport=httpx2.MockTransport(hub)),
                identity=RunnerIdentityHolder(RunnerIdentity(runner_id, runner_id, _NOW)),
            )
        )
    host_store = make_store(f"sqlite:///{tmp_path / 'host.db'}", None)
    host_stores = make_host_stores(host_store)
    host_stores.graph_artifacts.record_graph_artifacts(
        graph_id="gr_1",
        artifacts=[PinnedGraphArtifact(name="guide", ordinal=0, kind=ArtifactKind.ASSET, content="shared")],
        recorded_at=_NOW,
    )
    app = create_runner_app(
        RunnerConfig(root=tmp_path, db_url=db_url, hub_url="http://hub.local"),
        runners=tuple(seams),
        host_stores=host_stores,
        hub_retry_clock=no_retry_clock(),
        clock=clock,
    )
    with TestClient(app) as client:
        yield _Served(client, forwarded)


@pytest.mark.parametrize(("runner_id", "other"), [_RUNNERS, _RUNNERS[::-1]])
def test_one_runners_lease_is_invisible_to_the_others_lease_writes(served: _Served, runner_id: str, other: str) -> None:
    lease = f"lease_{runner_id}"
    writes: tuple[tuple[str, dict[str, Any]], ...] = (
        ("/heartbeat", {"json": {"lease_id": lease}}),
        (f"/leases/{lease}/session-end", {}),
        (f"/leases/{lease}/asks", {"json": {"question": "which?"}, "headers": _token(runner_id)}),
        (f"/leases/{lease}/attachments", {"json": {"name": "n", "content": "c"}, "headers": _token(runner_id)}),
    )

    assert [served.post(other, path, **kwargs).status_code for path, kwargs in writes] == [404] * len(writes)
    assert served.get(other, "/asks").json() == {"items": []}

    assert [served.post(runner_id, path, **kwargs).status_code for path, kwargs in writes] == [200, 200, 201, 200]
    assert [ask["lease_id"] for ask in served.get(runner_id, "/asks").json()["items"]] == [lease]
    assert served.get(other, "/asks").json() == {"items": []}


@pytest.mark.parametrize(("runner_id", "other"), [_RUNNERS, _RUNNERS[::-1]])
def test_each_runner_lists_only_its_own_leases_and_segments(served: _Served, runner_id: str, other: str) -> None:
    assert [item["lease_id"] for item in served.get(runner_id, "/leases").json()["items"]] == [f"lease_{runner_id}"]
    assert served.get(runner_id, f"/chunks/ch_{other}/transcripts").json()["segments"] == []
    assert served.get(runner_id, f"/leases/lease_{other}/transcript").status_code == 404
    assert served.get(runner_id, f"/leases/lease_{runner_id}/transcript").status_code == 200


def test_both_runners_read_the_hosts_one_graph_artifact_set(served: _Served) -> None:
    for runner_id in _RUNNERS:
        response = served.get(
            runner_id, f"/leases/lease_{runner_id}/artifacts", params={"scope": "graph"}, headers=_token(runner_id)
        )
        assert [row["content"] for row in response.json()] == ["shared"]
    assert served.forwarded == []


def test_each_runner_asks_its_hub_for_its_own_gate_decisions(served: _Served) -> None:
    for runner_id in _RUNNERS[::-1]:
        assert served.get(runner_id, "/gate-decisions").status_code == 200

    assert served.forwarded == [
        f"http://{runner_id}.local/api/fleet/runners/{runner_id}/decisions" for runner_id in _RUNNERS[::-1]
    ]


@pytest.mark.parametrize(
    ("method", "path", "kwargs"),
    [
        ("post", "/leases/lease_rn_a/asks", {"json": {}}),
        ("post", "/leases/lease_rn_a/attachments", {"json": {}}),
        ("post", "/leases/lease_rn_a/git-commits", {"json": {}}),
        ("get", "/leases/lease_rn_a/artifacts", {"params": {"scope": "nowhere"}}),
        ("get", "/leases/lease_rn_a/analytics/counts/files", {"params": {"limit": 0}}),
    ],
)
def test_an_invalid_and_unauthorized_request_is_answered_422(
    served: _Served, method: str, path: str, kwargs: dict[str, Any]
) -> None:
    send = served.post if method == "post" else served.get

    assert send("rn_a", path, headers={"X-Blizzard-Lease-Token": "wrong"}, **kwargs).status_code == 422
    assert served.forwarded == []


def _not_wired(label: str) -> tuple[int, dict[str, str]]:
    return 503, {"detail": f"{label} not wired — start via `blizzard runner host`"}


_WRONG = {"X-Blizzard-Lease-Token": "wrong"}
_ASK = {"question": "which?"}
_ATTACHMENT = {"name": "n", "content": "c"}
_COMMIT = {"repo": "acme/widget", "branch": "b", "commit": "a" * 40}


@pytest.mark.parametrize(
    ("method", "path", "body", "label"),
    [
        ("GET", "/leases", None, "lease service"),
        ("GET", "/leases/lease_1/transcript", None, "transcript service"),
        ("GET", "/chunks/ch_1/transcripts", None, "transcript service"),
        ("GET", "/chunks/ch_1/transcripts/seg_1", None, "transcript service"),
        ("POST", "/leases/lease_1/attachments", _ATTACHMENT, "attachment service"),
        ("POST", "/leases/lease_1/git-commits", _COMMIT, "git-commit declaration service"),
        ("GET", "/leases/lease_1/attachments", None, "runner store"),
        ("POST", "/heartbeat", {"lease_id": "lease_1"}, "runner store"),
        ("POST", "/leases/lease_1/session-end", None, "runner store"),
        ("POST", "/leases/lease_1/asks", _ASK, "runner store"),
        ("GET", "/asks", None, "runner store"),
        ("GET", "/facts", None, "runner status service"),
        ("GET", "/escalations", None, "runner status service"),
        ("GET", "/gate-decisions", None, "runner identity"),
    ],
)
def test_a_runner_with_nothing_wired_refuses_each_route_by_name(
    tmp_path: Path, method: str, path: str, body: dict[str, str] | None, label: str
) -> None:
    with runner_client(create_runner_app(RunnerConfig(root=tmp_path, db_url="sqlite://"))) as client:
        response = client.request(method, "/api" + path, json=body, headers=_WRONG)

    assert (response.status_code, response.json()) == _not_wired(label)


@pytest.fixture
def stores_only(tmp_path: Path) -> Generator[TestClient]:
    """A runner holding its stores and one lease, but none of the services over them."""
    db_url = f"sqlite:///{tmp_path / 'runner.db'}"
    store = make_store(db_url, "rn_a")
    _mint(store, "rn_a")
    config = RunnerConfig(root=tmp_path, db_url=db_url, runner_id="rn_a")
    served = runner_seams(
        config,
        clock=FixedClock(_NOW),
        monotonic_clock=SystemMonotonicClock(),
        process=LinuxProcessProbe(),
        children=CHILDREN,
        runner_stores=make_stores(store),
    )
    assert served.lent is not None
    served = replace(served, lent=replace(served.lent, asks=None, lease_liveness=None, lease_sessions=None))
    with runner_client(create_runner_app(config, runners=(served,))) as client:
        yield client


@pytest.mark.parametrize(
    ("path", "body", "label"),
    [
        ("/heartbeat", {"lease_id": "lease_rn_a"}, "lease liveness service"),
        ("/leases/lease_rn_a/session-end", None, "lease session service"),
        ("/leases/lease_rn_a/asks", _ASK, "ask service"),
    ],
)
def test_a_service_taken_after_the_lease_check_is_refused_by_name_after_it(
    stores_only: TestClient, path: str, body: dict[str, str] | None, label: str
) -> None:
    unknown = stores_only.post(
        "/api" + path.replace("lease_rn_a", "lease_ghost"),
        json={"lease_id": "lease_ghost"} if path == "/heartbeat" else body,
        headers=_token("rn_a"),
    )
    authorized = stores_only.post("/api" + path, json=body, headers=_token("rn_a"))

    assert unknown.status_code == 404
    assert (authorized.status_code, authorized.json()) == _not_wired(label)


def test_a_bad_token_is_refused_ahead_of_the_ask_service(stores_only: TestClient) -> None:
    assert stores_only.post("/api/leases/lease_rn_a/asks", json=_ASK, headers=_WRONG).status_code == 403


@pytest.mark.parametrize(
    ("path", "body", "label"),
    [
        ("/leases/lease_ghost/attachments", _ATTACHMENT, "attachment service"),
        ("/leases/lease_ghost/git-commits", _COMMIT, "git-commit declaration service"),
    ],
)
def test_a_service_taken_ahead_of_the_lease_check_is_refused_by_name_before_it(
    stores_only: TestClient, path: str, body: dict[str, str], label: str
) -> None:
    response = stores_only.post("/api" + path, json=body, headers=_WRONG)

    assert (response.status_code, response.json()) == _not_wired(label)
