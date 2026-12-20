"""The domain writer's ``bounce-envelope`` body validates against the wire model, with nothing dropped."""

from __future__ import annotations

import json

import pytest

from winter_fleet.hub.delivery.hub_node import BouncedAction
from winter_fleet.hub.delivery.hub_node import BounceEnvelope as DomainEnvelope
from winter_fleet.hub.domain.chunk.delivery_read import DeliverySources
from winter_fleet.hub.domain.chunk.pr_markers import PrMarker
from winter_fleet.wire.bounce import BounceEnvelope

_PR = PrMarker("delivery-pr/acme/one/7", 1, "acme/one", 7, "https://forge.one/acme/one/pull/7")
_COMMITS = [
    {"repo": "acme/one", "branch": "feat/x", "commit": "a" * 40},
    {"repo": "acme/two", "branch": "feat/x", "commit": "b" * 40},
]
_ACTION = BouncedAction(name="land", choice="failure", log_artifact="hub-log.land")
# A body stored before hub steps stopped running commands: a failed step, and no action.
_LEGACY_STEP_BODY = {
    "cause": "failure",
    "detail": "acme/one did not land: `tests` exited 2",
    "unlanded": [{"repo": "acme/one", "branch": "feat/x", "commit": "a" * 40, "pr": None}],
    "step": {"name": "tests", "exit_code": 2, "output_tail": "boom", "log_artifact": "hub-log.tests"},
}


def _written(*, action: BouncedAction | None, pr_markers: list[PrMarker]) -> str:
    return DomainEnvelope.of(
        cause="failure",
        summary="delivery did not complete",
        commits=_COMMITS,
        sources=DeliverySources(pr_markers=pr_markers),
        action=action,
    ).serialize()


@pytest.mark.parametrize(
    "action",
    [None, _ACTION, BouncedAction(name="land", choice="failure", log_artifact=None)],
    ids=["no-action", "action", "action-no-log"],
)
@pytest.mark.parametrize("pr_markers", [[], [_PR]], ids=["no-pr", "pr"])
def test_every_serialized_form_validates_and_round_trips_without_a_dropped_key(
    action: BouncedAction | None, pr_markers: list[PrMarker]
) -> None:
    body = _written(action=action, pr_markers=pr_markers)

    parsed = BounceEnvelope.model_validate_json(body)

    assert parsed.model_dump(mode="json") == json.loads(body)
    assert [u.pr is not None for u in parsed.unlanded] == [bool(pr_markers), False]
    assert "step" not in json.loads(body)
    assert (parsed.action is not None) is (action is not None)


def test_a_pass_bounce_carries_its_facts_and_no_diagnostic() -> None:
    body = json.loads(_written(action=_ACTION, pr_markers=[]))

    assert body["detail"] == ""
    assert body["diagnostic"] is None
    assert body["cause"] == "failure"
    assert [u["repo"] for u in body["unlanded"]] == ["acme/one", "acme/two"]
    assert body["action"] == {"name": "land", "choice": "failure", "log_artifact": "hub-log.land"}


@pytest.mark.parametrize("pr_markers", [[], [_PR]], ids=["no-pr", "pr"])
def test_a_bounce_no_action_answered_carries_the_summary_as_detail_and_diagnostic(pr_markers: list[PrMarker]) -> None:
    body = json.loads(_written(action=None, pr_markers=pr_markers))

    assert body["detail"] == body["diagnostic"] == "delivery did not complete"
    assert body["action"] is None
    assert len(body["unlanded"]) == 2


def test_a_stored_wrapper_body_still_validates_with_no_diagnostic() -> None:
    stored: dict[str, object] = {
        "cause": "failure",
        "detail": "PR #7 in acme/one did not land: `land` answered failure",
        "unlanded": [],
        "action": None,
    }

    assert BounceEnvelope.model_validate(stored).diagnostic is None


def test_a_stored_step_envelope_still_validates_with_its_step_ignored() -> None:
    parsed = BounceEnvelope.model_validate(_LEGACY_STEP_BODY)

    assert parsed.action is None
    assert parsed.model_dump(mode="json") == {
        **{k: v for k, v in _LEGACY_STEP_BODY.items() if k != "step"},
        "action": None,
        "diagnostic": None,
    }


def test_the_envelope_names_the_latest_written_pr_not_the_highest_numbered() -> None:
    adopted = PrMarker("delivery-pr/acme/one/3", 1, "acme/one", 3, "https://forge.one/acme/one/pull/3")
    newer_number = PrMarker("delivery-pr/acme/one/7", 1, "acme/one", 7, "https://forge.one/acme/one/pull/7")

    body = json.loads(_written(action=None, pr_markers=[newer_number, adopted]))

    assert body["unlanded"][0]["pr"] == {"number": 3, "url": adopted.url}
