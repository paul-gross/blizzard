"""Every form of resume starts fresh when the step that opened the session had other access to the hub, and resumes it
when the access is the same (unit tier)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from tests.support.runner_fakes import make_envelope
from winter_fleet.foundation.node_steps import SessionMode
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.registry import UnknownHarnessError
from winter_fleet.runner.leases.model import Lease, PoolHead
from winter_fleet.runner.lifecycle.session import SessionResolver
from winter_fleet.runner.node_steps.envelope import EnvelopeNode

_SESSION = SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-1")
#: The three forms: `resume`, `resume:<node>` and `resume:<name>`, each as its envelope declares it.
_FORMS: dict[str, dict[str, Any]] = {
    "plain": {},
    "node": {"session_source": "build"},
    "named": {"session_source": "code", "session_name": "code"},
}


@dataclass
class _Leases:
    """One recorded session, opened by a step with ``acts_on_hub`` and reachable by every form."""

    acts_on_hub: bool

    def latest_session(self, chunk_id: str, node_name: str | None) -> SessionReference | None:
        assert chunk_id == "ch_1" and node_name in (None, "build")
        return _SESSION

    def lease_for_session(self, session: SessionReference) -> Lease | None:
        assert session == _SESSION
        now = datetime(2026, 12, 26, tzinfo=UTC)
        return Lease("lease_1", "ch_1", "gr_1", "nd_1", "build", 1, 2, now, acts_on_hub=self.acts_on_hub)

    def pool_head(self, chunk_id: str, session_name: str) -> PoolHead | None:
        assert (chunk_id, session_name) == ("ch_1", "code")
        return PoolHead(
            _SESSION.session_id, "lease_1", None, None, CLAUDE_CODE_HARNESS_ID, acts_on_hub=self.acts_on_hub
        )


@dataclass
class _Owner:
    """The harness registry: every owner resolves, or none does."""

    known: bool = True
    asked: int = 0

    def model_resolution(self, harness_id: str) -> object:
        self.asked += 1
        if not self.known:
            raise UnknownHarnessError(harness_id, ())
        return object()


def _node(form: str, *, acts_on_hub: bool) -> EnvelopeNode:
    return make_envelope(
        "ch_1",
        "operate",
        node_id="nd_operate",
        choices=[("pass", "ok")],
        session=SessionMode.RESUME,
        acts_on_hub=acts_on_hub,
        **_FORMS[form],
    ).node


def _resolver(leases: _Leases, owner: _Owner) -> SessionResolver:
    return SessionResolver(leases=cast(Any, leases), harnesses=cast(Any, owner))


@pytest.mark.parametrize("form", list(_FORMS))
@pytest.mark.parametrize("opened", [False, True])
@pytest.mark.parametrize("entering", [False, True])
def test_a_session_is_resumed_only_by_a_step_with_the_access_that_opened_it(
    form: str, opened: bool, entering: bool
) -> None:
    target = _resolver(_Leases(opened), _Owner()).resolve_resume("ch_1", _node(form, acts_on_hub=entering), "/ws")

    assert target.session == (_SESSION if opened == entering else None)
    assert not target.owner_unresolvable


@pytest.mark.parametrize("form", list(_FORMS))
def test_a_session_of_other_access_is_left_behind_whoever_owns_it(form: str) -> None:
    """An owner that no longer resolves blocks a resume; a session never to be resumed is not judged by it."""
    owner = _Owner(known=False)

    target = _resolver(_Leases(False), owner).resolve_resume("ch_1", _node(form, acts_on_hub=True), "/ws")

    assert target.session is None and not target.owner_unresolvable
    assert owner.asked == 0
