"""Effective nested FastAPI dependencies, grouped by runner-reached operation.

Source: exported app's effective routes and their recursive dependant trees,
not refusal declarations. Names identify callables, not parameter bindings or
closure values; changes to those still require separate inspection.
"""

ANNOTATE = "winter_fleet.hub.app._annotate_chunk"
REQUEST_CONFIG = "winter_fleet.hub.app._bind_request_config"
PROCESS = "winter_fleet.hub.api.resolution.process_request"
MACHINE = "winter_fleet.hub.api.auth.machine_credentials"
CONFIG_SERVICES = "winter_fleet.hub.api.request_config.request_config_services"
TENANT = {
    ANNOTATE,
    MACHINE,
    "winter_fleet.hub.api.auth_session.resolve_tenant",
    "winter_fleet.hub.api.auth_session.tenant_bound",
    "winter_fleet.hub.api.auth_session.tenant_request",
}
RUNNER = TENANT | {"winter_fleet.hub.api.auth.require_runner_principal"}
LIVE_SETTINGS = "winter_fleet.hub.api.fleet._live_settings"
FLEET_REQUEST = RUNNER | {
    LIVE_SETTINGS,
    "winter_fleet.hub.api.fleet.FleetRequest.of",
    "winter_fleet.hub.api.request_config.request_config",
}
HOST = TENANT | {"winter_fleet.hub.api.auth.require_host_principal"}

# Keys are the hub's effective route paths, not client-side parameter names.
GROUPS = [
    (
        RUNNER,
        """
GET /api/fleet/chunk-statuses
GET /api/fleet/chunks/{chunk_id}
GET /api/fleet/chunks/{chunk_id}/artifacts
GET /api/fleet/chunks/{chunk_id}/findings
GET /api/fleet/chunks/{chunk_id}/findings/{finding_id}
GET /api/fleet/chunks/{chunk_id}/garden/findings
GET /api/fleet/chunks/{chunk_id}/garden/proposals/page
GET /api/fleet/chunks/{chunk_id}/transcript-segments
GET /api/fleet/chunks/{chunk_id}/work-items
GET /api/fleet/questions/{question_id}
GET /api/fleet/scopes
GET /api/fleet/summary
GET /api/fleet/system-artifacts
GET /api/fleet/system-artifacts/{name}
POST /api/fleet/chunks/{chunk_id}/artifact-check
POST /api/fleet/chunks/{chunk_id}/hub-advance
POST /api/fleet/chunks/{chunk_id}/pause
POST /api/fleet/chunks/{chunk_id}/resume
POST /api/fleet/queue/peek
""",
    ),
    (
        RUNNER | {"winter_fleet.hub.api.fleet.AnalyticsWindow.of"},
        """
GET /api/fleet/chunks/{chunk_id}/analytics/counts/agent-types
GET /api/fleet/chunks/{chunk_id}/analytics/counts/files
GET /api/fleet/chunks/{chunk_id}/analytics/counts/nodes
GET /api/fleet/chunks/{chunk_id}/analytics/counts/skills
GET /api/fleet/chunks/{chunk_id}/analytics/spend/graphs
GET /api/fleet/chunks/{chunk_id}/analytics/spend/nodes
""",
    ),
    (
        FLEET_REQUEST,
        """
GET /api/fleet/chunks/{chunk_id}/envelope
POST /api/fleet/chunks/{chunk_id}/check-plan
GET /api/fleet/runners/{runner_id}
GET /api/fleet/runners/{runner_id}/decisions
PUT /api/fleet/runners/{runner_id}/mark/icon
POST /api/fleet/transcripts
POST /api/fleet/chunks/{chunk_id}/completions
POST /api/fleet/chunks/{chunk_id}/decisions
POST /api/fleet/chunks/{chunk_id}/release
POST /api/fleet/chunks/{chunk_id}/release-incomplete-binding
POST /api/fleet/chunks/{chunk_id}/release-throttled
POST /api/fleet/chunks/{chunk_id}/route-token
POST /api/fleet/chunks/{chunk_id}/route-token/recovery
POST /api/fleet/events
POST /api/fleet/runners
""",
    ),
    (
        {ANNOTATE, MACHINE, "winter_fleet.hub.api.idp.idp_enabled"},
        "GET /api/auth/authorize",
    ),
    ({ANNOTATE, "winter_fleet.hub.api.idp.idp_enabled"}, "GET /api/auth/jwks.json"),
    ({ANNOTATE}, "GET /api/me"),
    ({ANNOTATE, MACHINE}, "GET /api/fleet/identity"),
    (
        HOST,
        """
GET /api/fleet/host
POST /api/fleet/host
POST /api/fleet/host/events
PUT /api/fleet/host/mark/icon
POST /api/fleet/host/runners
POST /api/fleet/host/runners/{runner_id}/retire
""",
    ),
    (
        TENANT
        | {
            LIVE_SETTINGS,
            "winter_fleet.hub.api.auth.require_runner_principal_even_if_retired",
            "winter_fleet.hub.api.fleet.FleetRequest.of_even_if_retired",
            "winter_fleet.hub.api.request_config.request_config",
        },
        "POST /api/fleet/routes",
    ),
    (
        TENANT
        | {
            "winter_fleet.hub.api.auth.reject_runner_principal",
            "winter_fleet.hub.api.access.request_access",
            "winter_fleet.hub.api.access.gate.<locals>._at_tenant",
        },
        "POST /api/hosts",
    ),
    (TENANT | {"winter_fleet.hub.api.auth.require_runner_or_host_principal"}, "POST /api/fleet/sign-ins/confirm"),
]


def inventory() -> dict[tuple[str, str], set[str]]:
    result: dict[tuple[str, str], set[str]] = {}
    for dependencies, lines in GROUPS:
        for line in lines.strip().splitlines():
            method, path = line.split()
            key = (method, path)
            assert key not in result, f"duplicate dependency inventory {key}"
            result[key] = set(dependencies) | {REQUEST_CONFIG, PROCESS, CONFIG_SERVICES}
    return result
