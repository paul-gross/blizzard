"""The hub's permission vocabulary — every grantable :class:`Permission`, the bundle each :class:`Role` expands to, what
a hub administrator carries above any tenant role, and the set of every permission a principal ends up with. Only the
hub applies these rules, so they live here (``bzh:shared-kernel``); :class:`Role` and the :class:`Permission` vocabulary
the wire carries are shared."""

from __future__ import annotations

from winter_fleet.auth_core import Permission, Role
from winter_fleet.foundation.verb_area import VerbArea

#: ``guest`` holds only the read permission.
_GUEST_PERMISSIONS: frozenset[Permission] = frozenset({Permission.FLEET_VIEW})

#: Every permission a ``contributor`` (or higher) holds.
_CONTRIBUTOR_PERMISSIONS: frozenset[Permission] = _GUEST_PERMISSIONS | frozenset(
    {
        Permission.CHUNK_INGEST,
        Permission.CHUNK_CONTROL,
        Permission.QUESTION_ANSWER,
        Permission.GATE_RESOLVE,
        Permission.QUEUE_REORDER,
        Permission.TRANSCRIPT_READ,
        Permission.GARDEN_TRIAGE,
    }
)

#: ``admin`` holds the ``contributor`` permissions plus those listed here.
_ADMIN_PERMISSIONS: frozenset[Permission] = _CONTRIBUTOR_PERMISSIONS | frozenset(
    {
        Permission.RUNNER_PAUSE,
        Permission.RUNNER_RETIRE,
        Permission.RUNNER_ADD,
        Permission.GRAPH_EDIT,
        Permission.USER_MANAGE,
        Permission.ANALYTICS_ADMIN,
        Permission.CONFIG_EDIT,
        Permission.ROUTINE_EDIT,
        Permission.CADENCE_EDIT,
        Permission.LINK_EDIT,
        Permission.PROJECT_EDIT,
    }
)

#: ``superuser`` holds exactly the ``admin`` bundle; no role bundle holds a hub-level permission.
_SUPERUSER_PERMISSIONS: frozenset[Permission] = _ADMIN_PERMISSIONS

#: The static role -> permission-bundle map (``bzh:domain-core``) — code, never DB.
#: ``pending`` holds no permissions at all; ``guest`` holds exactly :attr:`Permission.FLEET_VIEW`.
ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.PENDING: frozenset(),
    Role.GUEST: _GUEST_PERMISSIONS,
    Role.CONTRIBUTOR: _CONTRIBUTOR_PERMISSIONS,
    Role.ADMIN: _ADMIN_PERMISSIONS,
    Role.SUPERUSER: _SUPERUSER_PERMISSIONS,
}


def expand(role: Role) -> frozenset[Permission]:
    """The full, expanded permission set a ``role`` carries — computed in exactly one place."""
    return ROLE_PERMISSIONS[role]


#: The permissions only a hub administrator holds, never expanded from a role (:func:`permissions_for`).
HUB_PERMISSIONS: frozenset[Permission] = frozenset(
    {
        Permission.TENANT_ADMIN,
        Permission.MEMBERSHIP_GRANT_ANY,
        Permission.HUB_ADMIN_GRANT,
        Permission.EXPORT_ADMIN,
        Permission.SETTINGS_ADMIN,
    }
)


#: The tenant verbs that count only when held tenant-wide: each acts on what the tenant owns.
TENANT_ONLY: frozenset[Permission] = frozenset(
    {
        Permission.GRAPH_EDIT,
        Permission.CONFIG_EDIT,
        Permission.RUNNER_ADD,
        Permission.RUNNER_PAUSE,
        Permission.RUNNER_RETIRE,
        Permission.ANALYTICS_ADMIN,
    }
)

#: The tenant verbs that can be held in a project as well as across the tenant.
PROJECT_VERBS: frozenset[Permission] = frozenset(
    {
        Permission.FLEET_VIEW,
        Permission.TRANSCRIPT_READ,
        Permission.CHUNK_INGEST,
        Permission.CHUNK_CONTROL,
        Permission.QUESTION_ANSWER,
        Permission.GATE_RESOLVE,
        Permission.QUEUE_REORDER,
        Permission.GARDEN_TRIAGE,
        Permission.ROUTINE_EDIT,
        Permission.CADENCE_EDIT,
        Permission.LINK_EDIT,
        Permission.PROJECT_EDIT,
        Permission.USER_MANAGE,
    }
)

#: What each tenant verb allows, in the operator's words — the order ``GET /api/verbs`` answers in.
VERB_HELP: dict[Permission, str] = {
    Permission.FLEET_VIEW: "See work, the queue, the backlog, events, the garden, and configuration.",
    Permission.TRANSCRIPT_READ: "Read what a worker saw and did, and the analytics drawn from it.",
    Permission.CHUNK_INGEST: "Put work forward: ingest a chunk, or create a work item.",
    Permission.CHUNK_CONTROL: (
        "Promote, pause, resume, requeue, restart, stop, complete, edit, and group work, and run a routine now."
    ),
    Permission.QUESTION_ANSWER: "Answer a question a worker asked.",
    Permission.GATE_RESOLVE: "Decide an open gate.",
    Permission.QUEUE_REORDER: "Change the order of the queue and the backlog.",
    Permission.GARDEN_TRIAGE: "Accept, pass on, and edit garden proposals, and settle findings.",
    Permission.ROUTINE_EDIT: "Change routines and the scopes they sweep.",
    Permission.CADENCE_EDIT: "Change cadences.",
    Permission.LINK_EDIT: (
        "Change or remove a project's links to work sources and repositories; held tenant-wide, add one."
    ),
    Permission.PROJECT_EDIT: "Change a project's own settings; held tenant-wide, create a project.",
    Permission.USER_MANAGE: "Grant and revoke roles; held tenant-wide, invite members and define roles.",
    Permission.GRAPH_EDIT: "Change graphs.",
    Permission.CONFIG_EDIT: "Change forges, credentials, secrets, work sources, repositories, urgencies, and settings.",
    Permission.RUNNER_ADD: "Add a host or a runner, place a runner under a host, or renew either's token.",
    Permission.RUNNER_PAUSE: "Pause and resume a runner.",
    Permission.RUNNER_RETIRE: "Retire and reinstate runners and hosts, and revoke their tokens.",
    Permission.ANALYTICS_ADMIN: "Rebuild analytics.",
}


def held_in(verb: Permission) -> VerbArea:
    """Where tenant ``verb`` can be held: ``project`` when a project grant can carry it, else ``tenant``."""
    return "project" if verb in PROJECT_VERBS else "tenant"


def permissions_for(role: Role | None, hub_admin: bool) -> frozenset[Permission]:
    """Every permission a principal holds: ``role``'s bundle (none without a role), plus
    :data:`HUB_PERMISSIONS` when ``hub_admin`` is true."""
    held: frozenset[Permission] = frozenset() if role is None else expand(role)
    return (held | HUB_PERMISSIONS) if hub_admin else held


def with_hub(tenant_verbs: frozenset[Permission], *, hub_admin: bool) -> frozenset[Permission]:
    """Every permission a principal holding ``tenant_verbs`` across a tenant holds there, with
    :data:`HUB_PERMISSIONS` when ``hub_admin`` is true."""
    return (tenant_verbs | HUB_PERMISSIONS) if hub_admin else tenant_verbs


def may_admit(permissions: frozenset[Permission]) -> bool:
    """Whether a principal holding ``permissions`` may admit work to the ready queue — what promoting a chunk by
    hand asks for, and so what a write leaving a cadence promoting its runs asks for beside its own permission."""
    return Permission.CHUNK_CONTROL in permissions


def may_edit_chunks(permissions: frozenset[Permission]) -> bool:
    """Whether a principal holding ``permissions`` may edit chunks — what a write moving open chunks to another
    urgency, such as a retire, asks for beside its own permission."""
    return Permission.CHUNK_CONTROL in permissions
