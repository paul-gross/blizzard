"""Runner enrollment — hub-minted runner identities and per-runner bearer tokens.

``add`` mints a runner's ``rn_`` id and bearer token together, and ``enroll`` rotates an existing
runner's token; each returns the plaintext exactly once."""

from __future__ import annotations

import secrets
from collections.abc import Sequence
from dataclasses import dataclass

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.tokens import TokenHash
from winter_fleet.hub.domain.runners.lifecycle_version import HostLifecycleVersion
from winter_fleet.hub.domain.runners.registration import (
    IWriteRunnerRegistry,
    RunnerAddition,
    RunnerRegistration,
    ServedEntry,
)
from winter_fleet.hub.domain.runners.served import IServedProjects, declaration_at_add

_log = get_logger("winter_fleet.hub.enrollment")

#: `secrets.token_urlsafe` byte count — 32 bytes -> a 43-character URL-safe token,
#: comfortably beyond brute-force range for a bearer credential.
_TOKEN_BYTES = 32

#: Who a rotation's revocation is recorded as — enrollment is an operator verb with no actor field.
ROTATION_ACTOR = "operator"


@domain_model
@dataclass(frozen=True)
class AddedRunner:
    """A runner :meth:`RunnerEnrollmentService.add` just added: its minted id, its initial name,
    the plaintext bearer token minted with the id — held nowhere else, so returned once — and the
    served declaration it was added with."""

    runner_id: str
    name: str
    token: str
    projects: tuple[ServedEntry, ...] = ()


class RunnerEnrollmentService:
    """Add runners and mint or rotate their bearer tokens; the store keeps only each token's sha256 hash."""

    def __init__(self, *, registry: IWriteRunnerRegistry, served_projects: IServedProjects, clock: IClock) -> None:
        self._registry = registry
        # The tenant's projects, which the served declaration resolves against.
        self._served_projects = served_projects
        self._clock = clock

    def add(
        self, name: str, *, by: str, projects: Sequence[str] | None = None, host: HostLifecycleVersion | None = None
    ) -> AddedRunner:
        """Mint a runner's ``rn_`` id and bearer token together and record it as a never-connected
        registration under the initial ``name``, added now by ``by``. Names are not unique: adding a
        name some runner already holds adds another runner. ``projects`` is the served declaration it
        starts with (:func:`~winter_fleet.hub.domain.runners.served.declaration_at_add`); an entry that
        resolves to no project raises :class:`~winter_fleet.hub.domain.runners.served.UnknownServedProject`
        before anything is minted. ``host`` is the host it is added under, if any, at the lifecycle version the add was
        decided on: a host that has moved past it raises
        :class:`~winter_fleet.hub.domain.runners.host.HostLifecycleConflict`, and nothing is added."""
        served = declaration_at_add(projects, self._served_projects)
        runner_id = Id.mint(IdPrefix.RUNNER, self._clock).value
        token = secrets.token_urlsafe(_TOKEN_BYTES)
        host_id = None if host is None else host.host_id
        self._registry.add(
            RunnerAddition(
                runner_id, name, TokenHash(token).hex, at=self._clock.now(), by=by, served=served, host_id=host_id
            ),
            expected_host=host,
        )
        _log.info(
            "runner added", runner_id=runner_id, name=name, by=by, projects=[e.entry for e in served], host_id=host_id
        )
        return AddedRunner(runner_id=runner_id, name=name, token=token, projects=served)

    def enroll(self, runner: RunnerRegistration) -> str:
        """Mint a fresh token for an added runner, connected or not, and return it once.

        Takes the loaded :class:`~winter_fleet.hub.domain.runners.registration.RunnerRegistration`
        rather than a bare id (``bzh:domain-takes-objects``); a retired runner raises ``RunnerRetired``."""
        token = secrets.token_urlsafe(_TOKEN_BYTES)
        rotation = runner.enroll(TokenHash(token).hex, by=ROTATION_ACTOR, at=self._clock.now())
        revocation_id = self._registry.rotate_token(rotation)
        _log.info("runner token enrolled", runner_id=runner.runner_id, rotated=revocation_id is not None)
        return token
