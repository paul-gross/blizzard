"""SQLAlchemy adapter for one tenant's invitations (package-private).

All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``); the domain sees only
:mod:`winter_fleet.hub.auth.invitations`' shapes. Each invitation is read beside the one ``invitation_facts`` row that
ended it, if any — an outer join, so a live invitation keeps its row. A new invitation names its role twice: the
built-in role in ``role``, which the release before reads, and that role's id in ``role_id``."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Row, Select
from sqlalchemy.exc import IntegrityError

from winter_fleet.auth_core import Role
from winter_fleet.hub.auth.grants import BuiltinRoleMissing
from winter_fleet.hub.auth.invitations import (
    Invitation,
    InvitationAlreadyResolved,
    InvitationOutcome,
    InvitationOutcomeKind,
    InvitationRecord,
    IWriteInvitationRepository,
)
from winter_fleet.hub.store.schema import invitation_facts, invitations, roles
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.tenancy import TenantId


class InvitationStore:
    """Read-write invitation adapter over one tenant's connections."""

    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    # --- reads ----------------------------------------------------------

    def get(self, invitation_id: str) -> InvitationRecord | None:
        with self._store.read("get invitation") as conn:
            row = conn.execute(self._records().where(invitations.c.invitation_id == invitation_id)).one_or_none()
        return _record(row) if row is not None else None

    def list(self) -> list[InvitationRecord]:
        with self._store.read("list invitations") as conn:
            rows = conn.execute(self._records().order_by(invitations.c.invitation_id)).all()
        return [_record(row) for row in rows]

    # --- writes ---------------------------------------------------------

    def create(self, invitation: Invitation) -> None:
        """Insert ``invitation`` with its built-in role's id beside ``role``; :class:`BuiltinRoleMissing`, writing
        nothing, when the tenant holds no such role."""
        with self._store.write("create invitation") as conn:
            role_id = conn.execute(
                self._store.select(roles, roles.c.role_id).where(roles.c.builtin == invitation.role.value)
            ).scalar_one_or_none()
            if role_id is None:
                raise BuiltinRoleMissing(invitation.role)
            conn.execute(
                self._store.insert(invitations).values(
                    invitation_id=invitation.invitation_id,
                    email=invitation.email,
                    role=invitation.role.value,
                    role_id=role_id,
                    token_hash=invitation.token_hash,
                    created_by=invitation.created_by,
                    created_at=invitation.created_at,
                    expires_at=invitation.expires_at,
                )
            )

    def record(self, outcome: InvitationOutcome) -> None:
        try:
            with self._store.write("record invitation outcome", expect=(IntegrityError,)) as conn, conn.begin_nested():
                conn.execute(
                    self._store.insert(invitation_facts).values(
                        invitation_id=outcome.invitation_id,
                        kind=outcome.kind.value,
                        actor_user_id=outcome.actor_user_id,
                        recorded_at=outcome.recorded_at,
                    )
                )
        except IntegrityError as exc:
            # The post-write re-check: an outcome another writer recorded since this one's caller read the invitation
            # wins on the one-fact-per-invitation index. The insert ran in its own savepoint, so a transaction this
            # write joined stays usable for the re-read and decides itself whether to roll back.
            winner = self.get(outcome.invitation_id)
            if winner is None or winner.outcome is None:
                raise
            raise InvitationAlreadyResolved(winner) from exc

    # --- helpers --------------------------------------------------------

    def _records(self) -> Select[Any]:
        ended = self._store.scope_join(
            invitations, invitation_facts, invitation_facts.c.invitation_id == invitations.c.invitation_id, isouter=True
        )
        return self._store.select(
            ended,
            *invitations.c,
            invitation_facts.c.kind,
            invitation_facts.c.actor_user_id,
            invitation_facts.c.recorded_at,
        )


def _record(row: Row[Any]) -> InvitationRecord:
    invitation = Invitation(
        invitation_id=row.invitation_id,
        tenant=TenantId(row.tenant_id),
        email=row.email,
        role=Role(row.role),
        token_hash=row.token_hash,
        created_by=row.created_by,
        created_at=row.created_at,
        expires_at=row.expires_at,
    )
    outcome = (
        None
        if row.kind is None
        else InvitationOutcome(
            invitation_id=row.invitation_id,
            kind=InvitationOutcomeKind(row.kind),
            actor_user_id=row.actor_user_id,
            recorded_at=row.recorded_at,
        )
    )
    return InvitationRecord(invitation, outcome)


_invitation_store_conforms: type[IWriteInvitationRepository] = InvitationStore
