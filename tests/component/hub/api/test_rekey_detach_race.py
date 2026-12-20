from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.support.scaffolding import build_hub, pointer_token, runner_token
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.route import IReadChunkRouteRepository

_YAML = """
name: default-delivery
entry: build
nodes:
  build:
    executor: runner
    prompt: |
      Build the change.
    judgement:
      prompt: |
        Assess the build.
      choices:
        pass:
          description: Complete and green.
          to: done
"""


def _register(hub: Any, runner_id: str) -> None:
    assert hub.client.post(
        "/api/fleet/runners",
        json={
            "runner_id": runner_id,
            "workspace_id": f"ws-{runner_id}",
            "capabilities": [{"harness_id": "claude", "default": True}],
        },
    ).is_success


def _claim(hub: Any, chunk_id: str, runner_id: str) -> None:
    resp = hub.client.post(
        "/api/fleet/routes",
        json={
            "chunk_id": chunk_id,
            "runner_id": runner_id,
            "workspace_id": f"ws-{runner_id}",
            "environment_ids": ["e1"],
        },
    )
    assert resp.status_code == 201, resp.text


def _claimed_chunk(hub: Any, runner_id: str = "runner-a") -> str:
    _register(hub, "runner-a")
    _register(hub, "runner-b")
    assert hub.client.post("/api/graphs", json={"definition_yaml": _YAML}).status_code == 201
    chunk_id = hub.client.post(
        "/api/chunks", json={"tokens": [pointer_token({"source": "default", "ref": "700"})]}
    ).json()["chunk_id"]
    assert hub.client.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    _claim(hub, chunk_id, runner_id)
    return str(chunk_id)


def _token_facts(hub: Any, chunk_id: str) -> int:
    facts = hub.default_adapter(IReadChunkFactsRepository).load_facts(chunk_id)
    return 0 if facts is None else len(facts.route_tokens_minted)


def _rekey_held_between_read_and_write(
    hub: Any, chunk_id: str, monkeypatch: pytest.MonkeyPatch, interleave: Callable[[], object], *, recovery: bool
) -> int:
    reached = threading.Event()
    release = threading.Event()
    route_repo = hub.default_adapter(IReadChunkRouteRepository)
    real_route_of = route_repo.route_of
    armed = [True]

    def _held_route_of(cid: str, *, transaction: Any = None) -> object:
        route = real_route_of(cid, transaction=transaction)
        if armed[0] and transaction is None:
            armed[0] = False
            reached.set()
            assert release.wait(timeout=5), "test never released the rekey"
        return route

    monkeypatch.setattr(route_repo, "route_of", _held_route_of)
    result: dict[str, int] = {}

    def _rekey() -> None:
        path = f"/api/fleet/chunks/{chunk_id}/route-token"
        if recovery:
            path += f"/recovery?route_id={real_route_of(chunk_id).route_id}"
        resp = hub.client.post(
            path,
            headers={"Authorization": f"Bearer {runner_token('runner-a')}"},
        )
        result["status"] = resp.status_code

    thread = threading.Thread(target=_rekey, name="rekey")
    thread.start()
    try:
        assert reached.wait(timeout=5), "the rekey never reached its (patched) pre-lock read"
        interleave()
    finally:
        release.set()
        thread.join(timeout=5)
    return result["status"]


@pytest.mark.parametrize("recovery", [False, True])
def test_a_detach_between_the_rekeys_read_and_write_refuses_it_and_mints_no_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recovery: bool
) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _claimed_chunk(hub)
    before = _token_facts(hub, chunk_id)

    status = _rekey_held_between_read_and_write(
        hub,
        chunk_id,
        monkeypatch,
        lambda: hub.client.post(f"/api/chunks/{chunk_id}/detach").raise_for_status(),
        recovery=recovery,
    )

    assert status == 404
    assert _token_facts(hub, chunk_id) == before


@pytest.mark.parametrize("recovery", [False, True])
def test_a_detach_and_reclaim_by_another_runner_refuses_the_former_holders_rekey(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recovery: bool
) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _claimed_chunk(hub)
    before = _token_facts(hub, chunk_id)

    def _detach_and_reclaim() -> None:
        hub.client.post(f"/api/chunks/{chunk_id}/detach").raise_for_status()
        _claim(hub, chunk_id, "runner-b")

    status = _rekey_held_between_read_and_write(hub, chunk_id, monkeypatch, _detach_and_reclaim, recovery=recovery)

    assert status == 403
    assert _token_facts(hub, chunk_id) == before + 1


@pytest.mark.parametrize(("recovery", "expected"), [(False, 200), (True, 403)])
def test_same_runner_replacement_is_fenced_only_for_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recovery: bool, expected: int
) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _claimed_chunk(hub)
    before = _token_facts(hub, chunk_id)

    def replace_route() -> None:
        hub.client.post(f"/api/chunks/{chunk_id}/detach").raise_for_status()
        _claim(hub, chunk_id, "runner-a")

    status = _rekey_held_between_read_and_write(hub, chunk_id, monkeypatch, replace_route, recovery=recovery)
    assert status == expected
    assert _token_facts(hub, chunk_id) == before + 1 + (not recovery)


def test_rekey_succeeds_when_the_route_hands_off_to_the_caller_before_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _claimed_chunk(hub, "runner-b")
    before = _token_facts(hub, chunk_id)
    handoff: dict[str, Any] = {}

    def transfer_route() -> None:
        hub.client.post(f"/api/chunks/{chunk_id}/detach").raise_for_status()
        _claim(hub, chunk_id, "runner-a")
        handoff["route"] = hub.default_adapter(IReadChunkRouteRepository).route_of(chunk_id)
        facts = hub.default_adapter(IReadChunkFactsRepository).load_facts(chunk_id)
        assert facts is not None
        handoff["facts"] = facts
        assert len(facts.route_tokens_minted) == before + 1

    status = _rekey_held_between_read_and_write(hub, chunk_id, monkeypatch, transfer_route, recovery=False)

    assert status == 200
    route = hub.default_adapter(IReadChunkRouteRepository).route_of(chunk_id)
    facts = hub.default_adapter(IReadChunkFactsRepository).load_facts(chunk_id)
    assert route is not None and facts is not None
    assert route.route_id == handoff["route"].route_id
    assert len(facts.route_tokens_minted) == before + 2
    assert facts.route_tokens_minted[-1].token_hash != handoff["facts"].route_tokens_minted[-1].token_hash


def test_a_sequential_rekey_of_a_held_chunk_mints_a_token(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _claimed_chunk(hub)

    resp = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/route-token", headers={"Authorization": f"Bearer {runner_token('runner-a')}"}
    )

    assert resp.status_code == 200, resp.text
    assert _token_facts(hub, chunk_id) == 2
