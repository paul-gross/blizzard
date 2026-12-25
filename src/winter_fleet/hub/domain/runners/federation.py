"""The client a hub-IdP sign-in names — a runner or a host — and who may be signed in to one.

One undifferentiated refusal, :class:`UnknownFederationClient`, covers every way a caller can fail to reach a client:
a redirect URI it never registered or reported, and a person who does not hold ``fleet:view`` across its tenant — a
hub administrator included — so probing reveals nothing about which client ids exist. Only past both can a caller tell
a retired client apart, through the record's own :class:`RunnerRetired` / :class:`HostRetired`.

A runner or host later asks whether a person it signed in may still be: :func:`confirm_sign_in` answers by the same
rule, refusing with :class:`SignInEnded`."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from winter_fleet.auth_core import Permission, Role
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.auth.reach import TENANT, Grant, reach_of, tenant_grant
from winter_fleet.hub.domain.runners.host import Host
from winter_fleet.hub.domain.runners.registration import RunnerRegistration
from winter_fleet.hub.tenancy import TenantId


class UnknownFederationClient(Exception):
    """A sign-in names a client the caller cannot reach: an unregistered redirect URI, or no ``fleet:view`` across
    the client's tenant. The reason is deliberately not carried."""

    def __init__(self) -> None:
        super().__init__("unknown client or unregistered redirect_uri")


class SignInEnded(Exception):
    """A person may no longer be signed in to a runner or host of the tenant. Why — a grant gone, no membership, no
    such person — is deliberately not carried."""

    def __init__(self) -> None:
        super().__init__("this person may no longer be signed in here")


@domain_model
@dataclass(frozen=True)
class SignedInReach:
    """What a runner or host is told of a person signed in to it: a built-in role's name for a client that reads
    only ``role``, and the verbs held across the tenant, sorted, for one that reads ``verbs``."""

    role: Role
    verbs: tuple[Permission, ...]


def signed_in_reach(grants: Sequence[Grant] | None) -> SignedInReach | None:
    """What a person holding ``grants`` in a tenant — ``None`` for no membership there — is signed in to its runners
    and hosts with, or ``None`` when they do not hold ``fleet:view`` across it. A role the tenant defined reads as
    ``guest``, a role every runner knows."""
    if grants is None:
        return None
    reach = reach_of(grants)
    held = tenant_grant(grants)
    if held is None or not reach.allows(Permission.FLEET_VIEW, TENANT):
        return None
    role = Role.GUEST if held.role.builtin is None else Role(held.role.builtin)
    return SignedInReach(role=role, verbs=tuple(sorted(reach.verbs_in(TENANT), key=lambda verb: verb.value)))


def confirm_sign_in(grants: Sequence[Grant] | None) -> SignedInReach:
    """What a person holding ``grants`` is still signed in with; :class:`SignInEnded` when they may not be."""
    reach = signed_in_reach(grants)
    if reach is None:
        raise SignInEnded
    return reach


@domain_model
@dataclass(frozen=True)
class FederationClient:
    """A runner or host a sign-in names, in the tenant it was added in."""

    tenant: TenantId
    record: RunnerRegistration | Host

    def admit(self, redirect_uri: str) -> None:
        """Refuse a ``redirect_uri`` the client never registered or reported — the open-redirect guard, judged
        before the caller is authenticated, so nobody is bounced to a provider on its behalf."""
        if not self.record.is_federation_target(redirect_uri):
            raise UnknownFederationClient

    def federate(self, redirect_uri: str, *, grants: Sequence[Grant] | None) -> SignedInReach:
        """What the client's token carries for a person holding ``grants`` in its tenant — ``None`` for no
        membership. Refuses, in order: an unregistered ``redirect_uri``, no ``fleet:view`` across the tenant, then a
        retired client (past which only such a person can tell it apart)."""
        self.admit(redirect_uri)
        reach = signed_in_reach(grants)
        if reach is None:
            raise UnknownFederationClient
        self.record.refuse_federation(redirect_uri)
        return reach
