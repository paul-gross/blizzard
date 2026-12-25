"""The exhaustive three-plane route classification guard.

Every mounted route is asserted human (gated by its one ``gate(<verb>, at=...)`` or ``member()``, or by
``require_hub(<permission>)`` when it serves no tenant), fleet (mounted under ``/api/fleet/*``,
gated at router level), or public (no gate at all). Human tenant routes and fleet routes resolve
their tenant at router level; hub-level and public routes resolve none. The table is exhaustive
both ways: every live route must appear, every entry must resolve. A tenant route that admits a
hub-level permission without a membership is named, with that permission, in :data:`_ADMITTING`.

The census (``engineering:one-check``): every human tenant route declares exactly one gate across its whole dependency
tree, with the verb its classification in :data:`HUMAN` names.
"""

from __future__ import annotations

from pathlib import Path
from types import FunctionType

from fastapi import APIRouter, Depends, FastAPI
from fastapi.routing import APIRoute

from tests.support.route_classes import FLEET, FLEET_CLAIM, HUB_LEVEL, HUMAN, api_routes, dependency_names, live_routes
from tests.support.scaffolding import build_hub
from winter_fleet.auth_core import Permission
from winter_fleet.hub.api.access import GateSpec, gate, gate_of, member
from winter_fleet.hub.api.auth_session import TenantBoundAdmitting, require_hub

# --- The three-plane table --------------------------------------------------

#: Public plane — no permission gate; reachable with no session at all.
_PUBLIC: set[tuple[str, str]] = {
    ("GET", "/api/health"),
    ("GET", "/api/flags"),
    ("GET", "/api/ready"),
    ("GET", "/api/me"),
    ("GET", "/api/auth/providers"),
    ("GET", "/api/auth/{name}/authorize"),
    ("GET", "/api/auth/{name}/callback"),
    ("POST", "/api/auth/logout"),
    # The hub-as-IdP surface — `authorize` authenticates the browser
    # itself rather than being gated by one; `jwks.json` is public key material.
    ("GET", "/api/auth/authorize"),
    ("GET", "/api/auth/jwks.json"),
    # The CLI's PKCE code exchange — there is no session yet at this
    # point, that is what this route mints.
    ("POST", "/api/auth/cli/token"),
    # The runner identity route — under `/api/fleet` but outside the fleet gate: it
    # reads the bearer token itself, so it can answer why the hub refuses one.
    ("GET", "/api/fleet/identity"),
}


#: The tenant routes whose router admits a person holding the named hub-level permission into a tenant they
#: hold no membership in (``TenantBoundAdmitting``) — each gated ``gate(<verb>, or_hub=<permission>)``, the admitted
#: permission its ``or_hub``. Every other tenant route answers a non-member ``404``.
_ADMITTING: dict[tuple[str, str], Permission] = {
    # A hub administrator grants and revokes a membership in any tenant; listing members takes a membership.
    ("PUT", "/api/members/{user_id}"): Permission.MEMBERSHIP_GRANT_ANY,
    ("DELETE", "/api/members/{user_id}"): Permission.MEMBERSHIP_GRANT_ANY,
    # The hub administrator gives a tenant with no admin yet its first one by invitation.
    ("POST", "/api/invitations"): Permission.MEMBERSHIP_GRANT_ANY,
    ("GET", "/api/invitations"): Permission.MEMBERSHIP_GRANT_ANY,
    ("POST", "/api/invitations/{invitation_id}/revocations"): Permission.MEMBERSHIP_GRANT_ANY,
}


#: Host plane — the ``/api/fleet/host*`` routes a host's bearer token reaches, and nothing else.
_HOST: set[tuple[str, str]] = {
    ("POST", "/api/fleet/host"),
    ("GET", "/api/fleet/host"),
    ("POST", "/api/fleet/host/runners"),
    ("POST", "/api/fleet/host/runners/{runner_id}/retire"),
    ("POST", "/api/fleet/host/events"),
    ("PUT", "/api/fleet/host/mark/icon"),
}


#: Sign-in plane — the routes either a runner's or a host's bearer token reaches, judged by whichever it is.
_RUNNER_OR_HOST: set[tuple[str, str]] = {
    ("POST", "/api/fleet/sign-ins/confirm"),
}


def _permission_of(call: object) -> Permission | None:
    """The exact :class:`Permission` a gate declares, or a ``require_hub(<permission>)`` dependency closes
    over, or ``None`` if ``call`` is neither — read off the live dependency rather than a second hand-maintained
    map, so this cannot silently drift from what the route actually enforces."""
    spec = gate_of(call)
    if spec is not None:
        return spec.verb
    call = getattr(call, "__dishka_orig_func__", call)
    if isinstance(call, FunctionType) and call.__name__ == "_hub_dependency":
        freevars = call.__code__.co_freevars
        closure = call.__closure__ or ()
        for name, cell in zip(freevars, closure, strict=True):
            if name == "permission":
                return cell.cell_contents
        return None
    return None


def test_permission_introspection_reads_injected_hub_gate() -> None:
    assert _permission_of(require_hub(Permission.MEMBERSHIP_GRANT_ANY)) == Permission.MEMBERSHIP_GRANT_ANY
    assert _permission_of(lambda: None) is None


def _admitted_permission(route: APIRoute) -> Permission | None:
    """The hub-level permission ``route``'s router admits a non-member under, or ``None`` on a plain router."""
    for dep in route.dependant.dependencies:
        if isinstance(dep.call, TenantBoundAdmitting):
            return dep.call.permission
    return None


def _gate_alternative(route: APIRoute) -> Permission | None:
    """The hub-level permission ``route``'s gate admits in place of its own verb (``or_hub``), or ``None``."""
    for spec in _gates(route):
        if spec.or_hub is not None:
            return spec.or_hub
    return None


def _gates(route: APIRoute) -> list[GateSpec]:
    """Every gate declared anywhere in ``route``'s dependency tree, each distinct dependency once."""
    found: dict[int, GateSpec] = {}
    pending = list(route.dependant.dependencies)
    while pending:
        dep = pending.pop()
        spec = gate_of(dep.call)
        if spec is not None:
            found[id(dep.call)] = spec
        pending.extend(dep.dependencies)
    return list(found.values())


def census_breaches(
    routes: dict[tuple[str, str], APIRoute], classification: dict[tuple[str, str], Permission | None]
) -> list[str]:
    """Every tenant route in ``classification`` that declares no gate, more than one, or a verb other than its
    classification's (``None`` classifies a :func:`member` route)."""
    breaches: list[str] = []
    for key, verb in sorted(classification.items()):
        gates = _gates(routes[key])
        if len(gates) != 1:
            breaches.append(f"{key}: {len(gates)} gates")
        elif gates[0].verb != verb:
            breaches.append(f"{key}: declares {gates[0].verb}, classified {verb}")
    return breaches


def test_every_tenant_route_declares_exactly_its_classified_gate(tmp_path: Path) -> None:
    """The census over the live app: one gate per human tenant route, of the verb :data:`HUMAN` classifies it."""
    by_key = _routes_by_key(build_hub(tmp_path).wired_app)
    tenant: dict[tuple[str, str], Permission | None] = {
        key: verb for key, verb in HUMAN.items() if key not in HUB_LEVEL
    }
    assert census_breaches(by_key, tenant) == []


def test_the_census_fails_a_route_with_no_gate_two_gates_or_another_verb() -> None:
    """The census refuses each of the three ways a route can break the rule."""
    router = APIRouter()

    @router.get("/none")
    def none() -> None: ...

    @router.get("/two", dependencies=[Depends(gate(Permission.FLEET_VIEW)), Depends(gate(Permission.CHUNK_CONTROL))])
    def two() -> None: ...

    @router.get("/other", dependencies=[Depends(gate(Permission.CHUNK_CONTROL))])
    def other() -> None: ...

    @router.get("/right", dependencies=[Depends(gate(Permission.FLEET_VIEW))])
    def right() -> None: ...

    @router.get("/mine", dependencies=[Depends(member())])
    def mine() -> None: ...

    app = FastAPI()
    app.include_router(router)
    routes = {("GET", route.path): route for route in api_routes(app)}
    classification: dict[tuple[str, str], Permission | None] = {
        ("GET", "/none"): Permission.FLEET_VIEW,
        ("GET", "/two"): Permission.FLEET_VIEW,
        ("GET", "/other"): Permission.FLEET_VIEW,
        ("GET", "/right"): Permission.FLEET_VIEW,
        ("GET", "/mine"): None,
    }

    assert census_breaches(routes, classification) == [
        "('GET', '/none'): 0 gates",
        "('GET', '/other'): declares chunk:control, classified fleet:view",
        "('GET', '/two'): 2 gates",
    ]


def _required_permission(route: APIRoute) -> Permission | None:
    """The permission (see :func:`_permission_of`) the first recognized dependency on
    ``route`` enforces, or ``None`` if none of its dependencies are of a recognized
    shape."""
    for dep in route.dependant.dependencies:
        permission = _permission_of(dep.call)
        if permission is not None:
            return permission
    return None


def _routes_by_key(app: FastAPI) -> dict[tuple[str, str], APIRoute]:
    by_key: dict[tuple[str, str], APIRoute] = {}
    for route in api_routes(app):
        for method in route.methods or set():
            if method == "HEAD":
                continue
            by_key[(method, route.path)] = route
    return by_key


def test_every_live_route_is_classified(tmp_path: Path) -> None:
    """No route is unclassified: every live route appears in exactly one of the three
    plane tables — a newly added, unnamed route fails this assertion."""
    app = build_hub(tmp_path).wired_app
    assert isinstance(app, FastAPI)
    live = live_routes(app)
    classified = _PUBLIC | set(HUMAN) | FLEET | _HOST | _RUNNER_OR_HOST | {FLEET_CLAIM}
    unclassified = live - classified
    assert not unclassified, f"unclassified route(s): {sorted(unclassified)}"


def test_every_classified_route_is_still_live(tmp_path: Path) -> None:
    """The inverse check: no table entry names a route that no longer exists (a
    renamed/removed route leaving a stale, silently-untested table row)."""
    app = build_hub(tmp_path).wired_app
    assert isinstance(app, FastAPI)
    live = live_routes(app)
    classified = _PUBLIC | set(HUMAN) | FLEET | _HOST | _RUNNER_OR_HOST | {FLEET_CLAIM}
    stale = classified - live
    assert not stale, f"table entry(ies) naming a route no longer mounted: {sorted(stale)}"


def test_human_routes_require_their_declared_permission(tmp_path: Path) -> None:
    """Every route named **human** actually carries a gate (or, serving no tenant, a ``require_hub``)
    for exactly the permission the table declares — introspected off the
    live route, not merely asserted by table membership."""
    by_key = _routes_by_key(build_hub(tmp_path).wired_app)
    for key, expected_permission in HUMAN.items():
        route = by_key[key]
        assert _required_permission(route) == expected_permission, key


def test_public_routes_carry_no_permission_gate(tmp_path: Path) -> None:
    """Every route named **public** carries no ``require(<permission>)`` dependency."""
    by_key = _routes_by_key(build_hub(tmp_path).wired_app)
    for key in _PUBLIC:
        route = by_key[key]
        assert _required_permission(route) is None, key


def test_fleet_routes_carry_the_runner_principal_gate_not_a_permission(tmp_path: Path) -> None:
    """Every route named **fleet** is gated by ``require_runner_principal``
    and carries no human ``require(<permission>)`` dependency —
    the fleet plane is not human-permission-gated at all."""
    by_key = _routes_by_key(build_hub(tmp_path).wired_app)
    for key in FLEET:
        route = by_key[key]
        assert "require_runner_principal" in dependency_names(route), key
        assert _required_permission(route) is None, key
    claim = by_key[FLEET_CLAIM]
    assert "require_runner_principal_even_if_retired" in dependency_names(claim)
    assert "require_runner_principal" not in dependency_names(claim)
    assert _required_permission(claim) is None


def test_host_routes_carry_the_host_principal_gate_and_never_the_runner_one(tmp_path: Path) -> None:
    """Every route named **host** is gated by ``require_host_principal`` and by no runner principal or human
    permission, so a runner's token resolves no host and a host's token resolves no runner."""
    by_key = _routes_by_key(build_hub(tmp_path).wired_app)
    for key in _HOST:
        route = by_key[key]
        names = dependency_names(route)
        assert "require_host_principal" in names, key
        assert "require_runner_principal" not in names, key
        assert "require_runner_principal_even_if_retired" not in names, key
        assert _required_permission(route) is None, key


def test_sign_in_routes_carry_the_runner_or_host_gate_alone(tmp_path: Path) -> None:
    """Every route named **runner or host** is gated by ``require_runner_or_host_principal``, resolves its tenant
    from the credential, and carries no single-principal gate or human permission."""
    by_key = _routes_by_key(build_hub(tmp_path).wired_app)
    for key in _RUNNER_OR_HOST:
        route = by_key[key]
        names = dependency_names(route)
        assert "require_runner_or_host_principal" in names, key
        assert "tenant_bound" in names, key
        assert not names & {
            "require_runner_principal",
            "require_runner_principal_even_if_retired",
            "require_host_principal",
        }, key
        assert _required_permission(route) is None, key


def test_no_other_fleet_route_accepts_the_host_principal(tmp_path: Path) -> None:
    by_key = _routes_by_key(build_hub(tmp_path).wired_app)
    for key in FLEET | {FLEET_CLAIM}:
        assert "require_host_principal" not in dependency_names(by_key[key]), key


def test_human_routes_resolve_their_tenant_unless_hub_level(tmp_path: Path) -> None:
    """A tenant route resolves its tenant at router level (``tenant_bound``, or
    ``TenantBoundAdmitting`` for a route in :data:`_ADMITTING`) and gates on a permission in it
    (``require``); a hub-level route resolves none and gates on a hub permission (``require_hub``)."""
    by_key = _routes_by_key(build_hub(tmp_path).wired_app)
    for key in HUMAN:
        names = dependency_names(by_key[key])
        resolvers = names & {"tenant_bound", "TenantBoundAdmitting"}
        if key in HUB_LEVEL:
            assert not resolvers and "_hub_dependency" in names, key
        else:
            expected = "TenantBoundAdmitting" if key in _ADMITTING else "tenant_bound"
            assert resolvers == {expected} and "_hub_dependency" not in names, key


def test_only_the_named_routes_admit_a_hub_permission_without_a_membership(tmp_path: Path) -> None:
    """Exhaustive both ways: a live route's router admits a non-member exactly when the route is in
    :data:`_ADMITTING`, under exactly the permission named there, which its gate takes as the
    alternative to its tenant permission."""
    by_key = _routes_by_key(build_hub(tmp_path).wired_app)
    assert set(_ADMITTING) <= set(HUMAN) - HUB_LEVEL
    for key, route in by_key.items():
        assert _admitted_permission(route) == _ADMITTING.get(key), key
    for key, admitted in _ADMITTING.items():
        assert _gate_alternative(by_key[key]) == admitted, key


def test_the_admission_introspection_reads_an_admitting_route() -> None:
    """The introspection the admission table is checked by recognizes an admitting router and its gate."""
    router = APIRouter(dependencies=[Depends(TenantBoundAdmitting(Permission.MEMBERSHIP_GRANT_ANY))])

    @router.get(
        "/scratch", dependencies=[Depends(gate(Permission.USER_MANAGE, or_hub=Permission.MEMBERSHIP_GRANT_ANY))]
    )
    def scratch() -> None: ...

    app = FastAPI()
    app.include_router(router)
    (route,) = api_routes(app)

    assert _admitted_permission(route) is Permission.MEMBERSHIP_GRANT_ANY
    assert _gate_alternative(route) is Permission.MEMBERSHIP_GRANT_ANY
    assert _required_permission(route) is Permission.USER_MANAGE


def test_fleet_routes_resolve_their_tenant_and_public_routes_none(tmp_path: Path) -> None:
    """A fleet route's tenant is its credential's, resolved at router level; a public route
    serves no tenant."""
    by_key = _routes_by_key(build_hub(tmp_path).wired_app)
    for key in FLEET | _HOST | _RUNNER_OR_HOST | {FLEET_CLAIM}:
        assert "tenant_bound" in dependency_names(by_key[key]), key
    for key in _PUBLIC:
        assert "tenant_bound" not in dependency_names(by_key[key]), key
