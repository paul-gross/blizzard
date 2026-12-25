"""An act: one thing a caller did that changed something, as the hub keeps it.

A change records its act in its own transaction, so neither is ever there without the other. A request that changes
nothing records none."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.hub.auth.reach import Principal
from winter_fleet.hub.domain.projects.model import ProjectId

#: What a fact's own actor column holds for a runner that names no person.
UNNAMED_PERSON: Final = "operator"


class ViaKind(StrEnum):
    """How the caller of an act came."""

    SESSION = "session"
    RUNNER = "runner"


@domain_model
@dataclass(frozen=True)
class RunnerActor:
    """A runner acting with its own credential, naming no person."""

    runner_id: str
    runner_name: str


#: Whoever a service records an act for: a signed-in caller, or a runner acting on its own.
type Actor = Principal | RunnerActor


def person_of(actor: Actor) -> str:
    """What a fact's actor column records for ``actor``: the person's user id, or :data:`UNNAMED_PERSON`."""
    return actor.user_id if isinstance(actor, Principal) else UNNAMED_PERSON


@domain_model
@dataclass(frozen=True)
class Subject:
    """The record an act changed, and its name as it was then — its id, for a record with no name of its own."""

    kind: str
    id: str
    name: str


@domain_model
@dataclass(frozen=True)
class Act:
    """One act. ``kind`` is ``<record>.<act>``. ``user_id`` is ``None`` when a runner acted and named nobody, and
    ``identity`` is the automation identity's id and its name as it was then. A ``verb`` or ``via`` a newer hub wrote
    reads as :class:`Unrecognized`."""

    act_id: str
    at: datetime
    kind: str
    verb: Permission | Unrecognized | None
    project_id: ProjectId | None
    subject: Subject
    chunk_id: str | None
    user_id: str | None
    identity: tuple[str, str] | None
    via: ViaKind | Unrecognized
    via_id: str | None
    via_name: str | None


def act_by(
    actor: Actor,
    kind: str,
    verb: Permission | None,
    subject: Subject,
    *,
    project_id: ProjectId | None,
    chunk_id: str | None,
    at: datetime,
) -> Act:
    """The act of ``kind`` that ``actor`` did to ``subject`` at ``at``, under a fresh id."""
    runner = actor if isinstance(actor, RunnerActor) else None
    return Act(
        act_id=Id.mint_at(IdPrefix.ACT, at).value,
        at=at,
        kind=kind,
        verb=verb,
        project_id=project_id,
        subject=subject,
        chunk_id=chunk_id,
        user_id=actor.user_id if isinstance(actor, Principal) else None,
        identity=None,
        via=ViaKind.SESSION if runner is None else ViaKind.RUNNER,
        via_id=None if runner is None else runner.runner_id,
        via_name=None if runner is None else runner.runner_name,
    )


def chunk_act(
    actor: Actor,
    act: str,
    chunk_id: str,
    project_id: ProjectId | None,
    *,
    at: datetime,
    verb: Permission = Permission.CHUNK_CONTROL,
) -> Act:
    """``actor``'s ``chunk.<act>`` on ``chunk_id``."""
    subject = Subject("chunk", chunk_id, chunk_id)
    return act_by(actor, f"chunk.{act}", verb, subject, project_id=project_id, chunk_id=chunk_id, at=at)
