"""Runner-local role resolution, keyed by hub **username**.

Runner roles live **only** in ``winter-host.toml``'s ``[auth]``. Precedence: ``auth.superuser``
wins outright, then a ``[auth.users]`` override, then ``hub_role_default``. **No
identity is ever denied** — every branch resolves to a concrete :class:`Role`, keyed on
``username`` only, never ``email``, which is mutable and may be null.
A role the policy names replaces whatever verbs the
hub gave — in its token or in a later answer — with that role's own; only ``mirror`` passes the hub's verbs through."""

from __future__ import annotations

from dataclasses import dataclass

from winter_fleet.auth_core import Role
from winter_fleet.foundation.roles import domain_model

#: ``[auth].hub_role_default`` sentinel meaning "reproduce the hub's own claimed role"
#: rather than floor it to a fixed cap.
MIRROR = "mirror"


@domain_model
@dataclass(frozen=True)
class RolePolicy:
    """The runner's ``[auth]`` role precedence: the sovereign ``superuser``, the per-username
    ``users`` overrides, and the ``hub_role_default`` an unmatched identity falls back to."""

    superuser: str | None
    users: tuple[tuple[str, str], ...]
    hub_role_default: str


@domain_model
@dataclass(frozen=True)
class LocalRole:
    """A hub-federated ``username``/``hub_role`` pair, resolved against this runner's role policy.

    ``hub_role`` is the JWT's own coarse ``role`` claim (a :class:`Role` value), held as the
    unvalidated ``str`` it arrives as."""

    policy: RolePolicy
    username: str
    hub_role: str

    @property
    def named(self) -> Role | None:  # ast-grep-ignore: bzh:property-delegates
        """The role the policy itself names for this username — a superuser, a ``[auth.users]`` override, or a fixed
        ``hub_role_default`` — or ``None`` when it mirrors the hub."""
        if self.policy.superuser is not None and self.username == self.policy.superuser:
            return Role.SUPERUSER
        overrides = dict(self.policy.users)
        if self.username in overrides:
            return Role(overrides[self.username])
        if self.policy.hub_role_default == MIRROR:
            return None
        return Role(self.policy.hub_role_default)

    @property
    def role(self) -> Role:  # ast-grep-ignore: bzh:property-delegates
        named = self.named
        return named if named is not None else Role(self.hub_role)

    def verbs(self, hub_verbs: tuple[str, ...] | None) -> tuple[str, ...] | None:
        """The verbs the person holds here: the hub's ``hub_verbs`` while the policy mirrors it, else ``None`` — the
        named role's own, which the hub's never replace."""
        return hub_verbs if self.named is None else None
