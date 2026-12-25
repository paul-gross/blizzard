"""Runner-local role resolution precedence, keyed by hub username."""

from __future__ import annotations

from typing import TypedDict, Unpack

from winter_fleet.auth_core import Role
from winter_fleet.runner.auth.roles import LocalRole
from winter_fleet.runner.config import RunnerConfig


class _ConfigFields(TypedDict, total=False):
    auth_superuser: str | None
    auth_hub_role_default: str
    auth_users: tuple[tuple[str, str], ...]


def _config(**kwargs: Unpack[_ConfigFields]) -> RunnerConfig:
    from pathlib import Path

    return RunnerConfig(root=Path("."), db_url="sqlite://", **kwargs)


def test_per_user_override_beats_the_hub_claim() -> None:
    config = _config(auth_users=(("alice", "admin"),))
    assert LocalRole(config.role_policy, username="alice", hub_role="guest").role is Role.ADMIN


def test_hub_role_default_guest_caps_an_unmatched_hub_admin() -> None:
    config = _config(auth_hub_role_default="guest")
    assert LocalRole(config.role_policy, username="bob", hub_role="admin").role is Role.GUEST


def test_mirror_reproduces_the_hub_role() -> None:
    config = _config(auth_hub_role_default="mirror")
    assert LocalRole(config.role_policy, username="carol", hub_role="contributor").role is Role.CONTRIBUTOR


def test_mirror_reproduces_a_hub_pending_role() -> None:
    """A hub identity still `pending` (no role granted yet) mirrors to the
    runner as `pending` too — the fixed-cap floor and the mirror default both accept
    every :class:`Role` member, `pending` included, with no special-casing needed."""
    config = _config(auth_hub_role_default="mirror")
    assert LocalRole(config.role_policy, username="erin", hub_role="pending").role is Role.PENDING


def test_a_hub_guest_with_a_local_override_operates_the_runner() -> None:
    config = _config(auth_users=(("dave", "contributor"),))
    assert LocalRole(config.role_policy, username="dave", hub_role="guest").role is Role.CONTRIBUTOR


def test_no_hub_identity_is_ever_denied() -> None:
    config = _config(auth_hub_role_default="guest")
    role = LocalRole(config.role_policy, username="unknown-user", hub_role="guest").role
    assert role is Role.GUEST  # a concrete role, never a raised error


def test_auth_superuser_names_the_runners_own_sovereign() -> None:
    config = _config(auth_superuser="root-op", auth_hub_role_default="guest")
    assert LocalRole(config.role_policy, username="root-op", hub_role="guest").role is Role.SUPERUSER


def test_auth_superuser_wins_over_a_conflicting_per_user_override() -> None:
    config = _config(auth_superuser="root-op", auth_users=(("root-op", "guest"),))
    assert LocalRole(config.role_policy, username="root-op", hub_role="guest").role is Role.SUPERUSER


_TOKEN_VERBS = ("chunk:control", "fleet:view")


def test_a_superuser_the_runner_names_wins_over_the_hubs_verbs() -> None:
    local = LocalRole(_config(auth_superuser="root").role_policy, username="root", hub_role="guest")
    assert (local.role, local.verbs(_TOKEN_VERBS)) == (Role.SUPERUSER, None)


def test_a_users_role_the_runner_names_wins_over_the_hubs_verbs() -> None:
    local = LocalRole(_config(auth_users=(("alice", "guest"),)).role_policy, username="alice", hub_role="admin")
    assert (local.role, local.verbs(_TOKEN_VERBS)) == (Role.GUEST, None)


def test_a_default_role_the_runner_names_wins_over_the_hubs_verbs() -> None:
    local = LocalRole(_config(auth_hub_role_default="contributor").role_policy, username="bob", hub_role="admin")
    assert (local.role, local.verbs(_TOKEN_VERBS)) == (Role.CONTRIBUTOR, None)


def test_mirror_passes_the_hubs_verbs_through() -> None:
    local = LocalRole(_config(auth_hub_role_default="mirror").role_policy, username="carol", hub_role="guest")
    assert local.verbs(_TOKEN_VERBS) == _TOKEN_VERBS
