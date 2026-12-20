"""Every path that routes the SHIPPED ``advanced-development-workflow`` graph's ``deliver`` node to an agent leaves that
attempt's own ``delivery-findings`` — the ``land`` pass's where it wrote them, else the ones the turn runner hands the
router to write in the transaction that ends the turn — and a hub node that does not land writes none (component tier).

Each case stands at ``deliver``'s second visit, after the first visit's findings, so the newest findings are proven to
be this attempt's."""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.support.delivery_conflict_world import (
    _COMMIT,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.delivery_conflict_world
    github_double,
    mint_and_claim,
    seed_at_deliver_with_an_unlanded_commit,
)
from tests.support.github_double import RED, check
from tests.support.hub_node_artifacts import record_hub_asset
from tests.support.scaffolding import HubHarness, build_hub, report_lease
from winter_fleet.hub.delivery.action_pass import PassRun
from winter_fleet.hub.delivery.actions.land import Land
from winter_fleet.hub.delivery.flow_turn import TurnRunner
from winter_fleet.hub.domain.artifact.model import StoredArtifact
from winter_fleet.hub.domain.chunk.ports.artifacts import IReadChunkArtifactsRepository
from winter_fleet.hub.domain.chunk.pr_markers import pr_marker_content
from winter_fleet.hub.domain.config.credentials import CredentialUnavailable
from winter_fleet.hub.forge.landing import CheckOutcome, ForgeUnavailable, Mergeability
from winter_fleet.hub.forge.registry import ForgeRegistry

_EARLIER = "the first attempt's findings"
_VISIT = 2
#: Past ``deliver``'s authored ``poll_timeout``.
_PAST_DEADLINE = timedelta(seconds=10_800 + 60)
_PENDING = (check("ci", CheckOutcome.PENDING, "in_progress"),)


def _second_visit(
    tmp_path: Path, *, repos: tuple[str, ...] = ("acme/widget",), node: str = "deliver", **state: Any
) -> tuple[HubHarness, str]:
    """A chunk standing at ``node``'s second visit, the first ``deliver`` visit's findings recorded."""
    hub = build_hub(tmp_path, forges=github_double(**state).forges)
    chunk_id, nodes = mint_and_claim(hub)
    assert record_hub_asset(
        hub,
        chunk_id,
        node_id=nodes["deliver"],
        node_name="deliver",
        epoch=_VISIT - 1,
        name="delivery-findings",
        content=_EARLIER,
    )
    seed_at_deliver_with_an_unlanded_commit(hub, chunk_id, nodes, repos=repos, epoch=_VISIT, node=node)
    report_lease(hub, chunk_id, epoch=_VISIT, seq=1)
    return hub, chunk_id


def _findings(hub: HubHarness, chunk_id: str) -> list[StoredArtifact]:
    artifacts = hub.default_adapter(IReadChunkArtifactsRepository).load_artifacts(chunk_id)
    return sorted((a for a in artifacts if a.name == "delivery-findings"), key=lambda a: a.epoch)


def _newest(hub: HubHarness, chunk_id: str) -> str:
    """The newest ``delivery-findings``, asserted to be this visit's."""
    *earlier, newest = _findings(hub, chunk_id)
    assert [a.data for a in earlier] == [_EARLIER]
    assert newest.epoch == _VISIT and newest.node_name == "deliver"
    return newest.data


def _resolve_after(hub: HubHarness, chunk_id: str, outcome: str) -> None:
    assert hub.turn_outcome(chunk_id) == outcome
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["current_node_name"] == "resolve"


def _waited(hub: HubHarness, chunk_id: str) -> None:
    """A first pass that waits, then the clock past the poll deadline."""
    assert hub.turn_outcome(chunk_id) == "pending"
    hub.clock.advance(_PAST_DEADLINE)


def test_a_red_check_routes_this_attempts_findings(tmp_path: Path) -> None:
    hub, chunk_id = _second_visit(tmp_path, checks={_COMMIT: RED})

    _resolve_after(hub, chunk_id, "failure")

    assert "Cause: `check-failed`" in _newest(hub, chunk_id)


def test_a_conflict_routes_this_attempts_findings(tmp_path: Path) -> None:
    hub, chunk_id = _second_visit(tmp_path, mergeability=Mergeability.CONFLICTING)

    _resolve_after(hub, chunk_id, "conflict")

    assert "Cause: `merge-conflict`" in _newest(hub, chunk_id)


def test_a_poll_timeout_routes_this_attempts_findings(tmp_path: Path) -> None:
    hub, chunk_id = _second_visit(tmp_path, checks={_COMMIT: _PENDING})
    _waited(hub, chunk_id)

    _resolve_after(hub, chunk_id, "failure")

    findings = _newest(hub, chunk_id)
    assert "Cause: `checks-pending`" in findings and "No check failed." in findings


def test_a_forge_silent_at_the_final_build_routes_findings_naming_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub, chunk_id = _second_visit(tmp_path, checks={_COMMIT: _PENDING})
    _waited(hub, chunk_id)

    def silent(repository: Any, *, cut_off: Any, priority: Any) -> Any:
        raise ForgeUnavailable("the installation could not be read: ReadTimeout")

    monkeypatch.setattr(hub.default_adapter(ForgeRegistry), "repository_forge", silent)

    _resolve_after(hub, chunk_id, "failure")

    findings = _newest(hub, chunk_id)
    assert findings.startswith("The poll timed out after waiting 3h 1m.\nNo check state was read for: acme/widget.")
    assert re.search(r"## acme/widget#1 — \S+/pull/1\nCause: `forge-silent`", findings)
    assert "ReadTimeout" in findings


def test_an_overrun_final_pass_routes_findings_naming_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub, chunk_id = _second_visit(tmp_path, checks={_COMMIT: _PENDING})
    _waited(hub, chunk_id)

    async def overrun(self: TurnRunner, *args: Any) -> PassRun:
        return PassRun(overran=True)

    monkeypatch.setattr(TurnRunner, "_pass", overrun)

    _resolve_after(hub, chunk_id, "failure")

    findings = _newest(hub, chunk_id)
    assert re.search(r"## acme/widget#1 — \S+/pull/1\nCause: `land-error`", findings)
    assert "overran its final pass bound" in findings and "No check state was read for: acme/widget." in findings


def test_a_build_that_raises_routes_findings_naming_its_last_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub, chunk_id = _second_visit(tmp_path)

    def broken(self: TurnRunner, *args: Any) -> Any:
        raise RuntimeError("a malformed artifact ghp_abcdefghijklmnopqrstuvwxyz0123456789")

    monkeypatch.setattr(TurnRunner, "resolve", broken)

    _resolve_after(hub, chunk_id, "failure")

    findings = _newest(hub, chunk_id)
    assert "Cause: `land-error`" in findings
    assert "the build raised RuntimeError: a malformed artifact [redacted]" in findings
    assert "hub-log.land" in findings and "Traceback" not in findings and "ghp_" not in findings


def test_a_pass_that_raises_routes_findings_naming_its_last_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub, chunk_id = _second_visit(tmp_path)

    async def broken(self: Land, *args: Any) -> Any:
        raise RuntimeError("the pass broke")

    monkeypatch.setattr(Land, "take", broken)

    _resolve_after(hub, chunk_id, "failure")

    findings = _newest(hub, chunk_id)
    assert "Cause: `land-error`" in findings
    assert "the pass raised RuntimeError: the pass broke; its traceback is in hub-log.land" in findings
    assert "Traceback" not in findings


def test_a_refused_visit_routes_findings_naming_the_refusal(tmp_path: Path) -> None:
    hub, chunk_id = _second_visit(tmp_path, repos=("acme/unconfigured",))

    _resolve_after(hub, chunk_id, "failure")

    findings = _newest(hub, chunk_id)
    assert "## acme/unconfigured\nCause: `visit-refused`" in findings
    assert "repository-unresolved" in findings


def test_a_refused_visit_links_the_change_an_earlier_pass_opened(tmp_path: Path) -> None:
    hub, chunk_id = _second_visit(tmp_path, repos=("acme/unconfigured",))
    url = "https://github.example/acme/unconfigured/pull/7"
    nodes = hub.client.get(f"/api/chunks/{chunk_id}").json()
    assert record_hub_asset(
        hub,
        chunk_id,
        node_id=nodes["current_node_id"],
        node_name="deliver",
        epoch=_VISIT,
        name="delivery-pr/acme/unconfigured/7",
        content=pr_marker_content("acme/unconfigured", 7, url),
    )

    _resolve_after(hub, chunk_id, "failure")

    assert f"## acme/unconfigured#7 — {url}\nCause: `visit-refused`" in _newest(hub, chunk_id)


def test_an_unavailable_credential_routes_findings_naming_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub, chunk_id = _second_visit(tmp_path)

    def unavailable(repository: Any, *, cut_off: Any, priority: Any) -> Any:
        raise CredentialUnavailable("secret widget-token", retired=True)

    monkeypatch.setattr(hub.default_adapter(ForgeRegistry), "repository_forge", unavailable)

    _resolve_after(hub, chunk_id, "failure")

    findings = _newest(hub, chunk_id)
    assert "## acme/widget\nCause: `credential`" in findings
    assert "repository-secret-unavailable" in findings and "secret widget-token is retired" in findings


def test_a_refused_visit_at_a_hub_node_that_does_not_land_writes_no_findings(tmp_path: Path) -> None:
    hub, chunk_id = _second_visit(tmp_path, repos=("acme/unconfigured",), node="record-findings")

    hub.take_turns()

    artifacts = hub.default_adapter(IReadChunkArtifactsRepository).load_artifacts(chunk_id)
    assert any(a.name.startswith("hub-log.") and a.node_name == "record-findings" for a in artifacts)
    assert [a.data for a in _findings(hub, chunk_id)] == [_EARLIER]
