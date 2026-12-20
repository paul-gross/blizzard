"""Interpret durable observations of a revision with no CI checks."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum

from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.foundation.instants import as_utc, iso_utc
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.actions.effects import ActionEscalation
from winter_fleet.hub.domain.artifact.model import StoredArtifact

PREFIX = "empty-checks/"
#: Names an empty observation a later read of its repository's checks has overtaken.
SUPERSEDED_PREFIX = "empty-checks-superseded/"
#: The no-CI grace a repository that sets none waits.
DEFAULT_NO_CI_GRACE_SECONDS = 600


class Eligibility(Enum):
    ELIGIBLE = "eligible"
    INELIGIBLE = "ineligible"
    RECORD = "record"
    WAIT = "wait"
    ESCALATE = "escalate"


@domain_model
@dataclass(frozen=True)
class EligibilityDecision:
    outcome: Eligibility
    first: datetime | None = None


def eligibility(
    *,
    green: bool,
    empty: bool,
    allow_no_ci: bool,
    markers: tuple[StoredArtifact, ...],
    epoch: int,
    repository: str,
    sha: str,
    now: datetime,
    grace: timedelta,
) -> EligibilityDecision:
    """Decide eligibility and the empty-check grace from the current read and captured terms."""
    if green:
        return EligibilityDecision(Eligibility.ELIGIBLE)
    if not empty:
        return EligibilityDecision(Eligibility.INELIGIBLE)
    if allow_no_ci:
        return EligibilityDecision(Eligibility.ELIGIBLE)
    first = observation(markers, epoch, repository, sha)
    if first is None:
        return EligibilityDecision(Eligibility.RECORD)
    if as_utc(now) - as_utc(first) >= grace:
        return EligibilityDecision(Eligibility.ESCALATE, first)
    return EligibilityDecision(Eligibility.WAIT)


def marker_name(repository: str, sha: str) -> str:
    return f"{PREFIX}{repository}/{sha}"


def marker_content(repo: str, policy: str, sha: str, now: datetime) -> str:
    return json.dumps({"repo": repo, "policy": policy, "sha": sha, "at": iso_utc(now)})


def superseded_name(repository: str, sha: str) -> str:
    return f"{SUPERSEDED_PREFIX}{repository}/{sha}"


def overtaken_by_checks(markers: tuple[StoredArtifact, ...], epoch: int, repository: str) -> tuple[str, ...]:
    """The revisions of ``repository`` observed empty this epoch that no read of checks has yet superseded — what
    a read finding checks supersedes."""
    observed = f"{PREFIX}{repository}/"
    named = {row.name for row in markers if row.epoch == epoch}
    return tuple(
        sorted(
            name.removeprefix(observed)
            for name in named
            if name.startswith(observed) and superseded_name(repository, name.removeprefix(observed)) not in named
        )
    )


def observation(markers: tuple[StoredArtifact, ...], epoch: int, repository: str, sha: str) -> datetime | None:
    name = marker_name(repository, sha)
    return next(
        (
            as_utc(datetime.fromisoformat(json.loads(row.data)["at"]))
            for row in markers
            if row.epoch == epoch and row.name == name
        ),
        None,
    )


def missing_checks(
    repo: str, policy: str, sha: str, at: datetime, *, grace: timedelta | None = None
) -> ActionEscalation:
    """The missing-checks escalation: after ``grace`` ran out, or, with no ``grace``, after the visit's deadline
    expired."""
    evidence = f"No checks were observed at {iso_utc(at)} on SHA {sha}; " + (
        "the overall deadline expired before any check appeared"
        if grace is None
        else f"checks are still absent after the {int(grace.total_seconds())}-second grace period (no_ci_grace_seconds)"
    )
    return ActionEscalation(
        EscalationCause.MISSING_CHECKS,
        f"{repo} ({policy}): {evidence}. The captured landing terms are strict (allow_no_ci=false). "
        "Configure CI checks, or explicitly enable allow_no_ci for this repository if it intentionally has no CI, "
        "then requeue to capture the new terms.",
    )


def timeout_observation(markers: tuple[StoredArtifact, ...], node_id: str, epoch: int) -> ActionEscalation | None:
    """The missing-checks escalation a visit past its deadline owes: its newest empty observation no later read of
    checks superseded, ``None`` when every one was. ``markers`` are in durable write order."""
    visit = [row for row in markers if row.node_id == node_id and row.epoch == epoch]
    names = {row.name for row in visit}
    for row in reversed(visit):
        if row.name.startswith(PREFIX) and f"{SUPERSEDED_PREFIX}{row.name.removeprefix(PREFIX)}" not in names:
            data = json.loads(row.data)
            return missing_checks(data["repo"], data["policy"], data["sha"], datetime.fromisoformat(data["at"]))
    return None
