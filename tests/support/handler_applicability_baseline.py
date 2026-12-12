"""Reviewed registrations conservatively considered for each runner operation."""

HANDLERS = set(
    """\
blizzard.foundation.flags.flags.FlagOffError -> blizzard.hub.api.flag_guard.refuse_flag_off 5b1021b94dba42048e1c91b5a90cc69a8a039853f816bdf4f4f0611498bd410a
blizzard.foundation.flags.flags.FlagOffError -> blizzard.hub.api.flag_guard.refuse_flag_off transitive bcbf5899543940bf319606f122e65acb28eeff49fce5aa7f51090405f68a7bdf
blizzard.foundation.registry.interface.ServiceAbsent -> blizzard.hub.api.resolution.refuse_absent_service f0fe68b143db3a1998dd859112dc90b4c945664b3a6058f39dcaf549869269dd
blizzard.foundation.registry.interface.ServiceAbsent -> blizzard.hub.api.resolution.refuse_absent_service transitive 1e257bddc826b63212e2f399c5f771c14c7a0f97e41e789f84595b20e7bdd667
blizzard.hub.auth.memberships.MembershipRoleRefused -> blizzard.hub.api.members.refuse_membership_role c5ec0de2e41c981c628394954d27178b02f1ec0e121a94f4a2edc14bef0da5b6
blizzard.hub.domain.config.work_sources.BuiltInWorkSource -> blizzard.hub.api.work_source_params.refuse_built_in_work_source 06d3d22277234cf8e5d83a2f040b667a254c6684a40060d2db097517a46dc8ba
blizzard.hub.domain.projects.model.ProjectRequired -> blizzard.hub.api.project_params.refuse_project_required c7fe8991183e3ca1aa5ac6854e00b83b795769d7dca368c5dcb4a71378e36122
blizzard.hub.domain.projects.model.ProjectRequired -> blizzard.hub.api.project_params.refuse_project_required transitive be741964a41fa9d5d42cb39e584aa2c77d34ebea7b5665896e858eb4504bd011
blizzard.hub.domain.runners.host.HostRetired -> blizzard.hub.app._refuse_retired_host 730639be1f8c671f92139521f68c1279ba86182b05a29fd2ca699ccee0cb6238
blizzard.hub.domain.runners.host.HostRetired -> blizzard.hub.app._refuse_retired_host transitive bea6e2170b991da8acadb7572cdaba7d6cfe58227117392876a1313545c513f8
blizzard.hub.domain.runners.registration.RunnerRetired -> blizzard.hub.app._refuse_retired_runner e477618eac8c66823e63731fb522db3d7b126a1069868157cdb57571a3639ee5
blizzard.hub.domain.runners.registration.RunnerRetired -> blizzard.hub.app._refuse_retired_runner transitive f2dbaf92a3d0cf977359cb47fd35cb0b7682fea1c17557890637294af1420eb7
blizzard.hub.tenancy.TenantClosed -> blizzard.hub.api.auth_session.refuse_closed_tenant 577d924ea286425d1b8aebb006e391cdd0a1fd24efe8da70d288dd74c63cf17f
blizzard.hub.tenancy.TenantClosed -> blizzard.hub.api.auth_session.refuse_closed_tenant transitive 7514a5edd4ca8dbca5e2b0046e90c985370bf463e2422b81688a83ac9ebd5837
blizzard.hub.tenancy.UnknownTenant -> blizzard.hub.api.auth_session.refuse_closed_tenant 577d924ea286425d1b8aebb006e391cdd0a1fd24efe8da70d288dd74c63cf17f
blizzard.hub.tenancy.UnknownTenant -> blizzard.hub.api.auth_session.refuse_closed_tenant transitive 7514a5edd4ca8dbca5e2b0046e90c985370bf463e2422b81688a83ac9ebd5837
builtins.Exception -> blizzard.hub.app._log_unhandled_request_error 3c9fb426644d5b065e019bc44b5a62ef1f0d4187613215789f0cada4610d8345
builtins.Exception -> blizzard.hub.app._log_unhandled_request_error transitive 048a87f614b3110f4c354790a858a463b2b5bc21988211b6abcfc7ddf6503b1a
fastapi.exceptions.RequestValidationError -> blizzard.hub.app._validation_error ec35dbd53feccdad334301e4a7afb30a7a0e8800fc58c7cb35453bb871a1229e
fastapi.exceptions.RequestValidationError -> blizzard.hub.app._validation_error transitive e04d874154eae7e1b252b57c71e25ea8288b707973563f2a27bfedccef36f04f
fastapi.exceptions.WebSocketRequestValidationError -> fastapi.exception_handlers.websocket_request_validation_exception_handler 32773212f2be401c23e7d840347d435f9498bb340584921433d4b18aa2b229d6
starlette.exceptions.HTTPException -> blizzard.hub.api.problem_exceptions.problem_http_exception b7a7604130ccac17c4e52f4a950fead605e0d4b271b0e4dc2ddd0d4f5ce34075
starlette.exceptions.HTTPException -> blizzard.hub.api.problem_exceptions.problem_http_exception transitive a372a4b8d48707bfaab77eb0cfbb015ad6cda9a8524c9cc4b4ae6d0d9ff7cb46
""".splitlines()
)

OPERATIONS: set[tuple[str, str]] = {
    (method, path)
    for line in """\
GET /api/auth/authorize
GET /api/auth/jwks.json
GET /api/fleet/chunk-statuses
GET /api/fleet/chunks/{chunk_id}
GET /api/fleet/chunks/{chunk_id}/analytics/counts/agent-types
GET /api/fleet/chunks/{chunk_id}/analytics/counts/files
GET /api/fleet/chunks/{chunk_id}/analytics/counts/nodes
GET /api/fleet/chunks/{chunk_id}/analytics/counts/skills
GET /api/fleet/chunks/{chunk_id}/analytics/spend/graphs
GET /api/fleet/chunks/{chunk_id}/analytics/spend/nodes
GET /api/fleet/chunks/{chunk_id}/artifacts
GET /api/fleet/chunks/{chunk_id}/envelope
GET /api/fleet/chunks/{chunk_id}/findings
GET /api/fleet/chunks/{chunk_id}/findings/{finding_id}
GET /api/fleet/chunks/{chunk_id}/garden/findings
GET /api/fleet/chunks/{chunk_id}/garden/proposals/page
GET /api/fleet/chunks/{chunk_id}/transcript-segments
GET /api/fleet/chunks/{chunk_id}/work-items
GET /api/fleet/host
GET /api/fleet/identity
GET /api/fleet/questions/{question_id}
GET /api/fleet/runners/{runner_id}
GET /api/fleet/runners/{runner_id}/decisions
GET /api/fleet/scopes
GET /api/fleet/summary
GET /api/fleet/system-artifacts
GET /api/fleet/system-artifacts/{name}
GET /api/me
POST /api/fleet/chunks/{chunk_id}/completions
POST /api/fleet/chunks/{chunk_id}/decisions
POST /api/fleet/chunks/{chunk_id}/hub-advance
POST /api/fleet/chunks/{chunk_id}/pause
POST /api/fleet/chunks/{chunk_id}/release
POST /api/fleet/chunks/{chunk_id}/release-incomplete-binding
POST /api/fleet/chunks/{chunk_id}/release-throttled
POST /api/fleet/chunks/{chunk_id}/resume
POST /api/fleet/chunks/{chunk_id}/route-token
POST /api/fleet/chunks/{chunk_id}/route-token/recovery
POST /api/fleet/events
POST /api/fleet/host
POST /api/fleet/host/events
POST /api/fleet/host/runners
POST /api/fleet/host/runners/{runner_id}/retire
POST /api/fleet/queue/peek
POST /api/fleet/routes
POST /api/fleet/runners
POST /api/fleet/transcripts
POST /api/hosts
POST /api/fleet/chunks/{chunk_id}/artifact-check
POST /api/fleet/chunks/{chunk_id}/check-plan
""".splitlines()
    for method, _, path in [line.partition(" ")]
}

HTTP_HANDLER = "blizzard.hub.api.problem_exceptions.problem_http_exception"
PROBLEM_EXCEPTION = "blizzard.hub.api.problem_exceptions.ProblemHTTPException"
DIRECT_ENDPOINTS = {
    ("POST", "/api/fleet/chunks/{chunk_id}/check-plan"): ("check_plan", PROBLEM_EXCEPTION),
    ("POST", "/api/fleet/chunks/{chunk_id}/artifact-check"): ("check_artifact", PROBLEM_EXCEPTION),
    ("POST", "/api/fleet/chunks/{chunk_id}/hub-advance"): ("hub_advance", PROBLEM_EXCEPTION),
    ("GET", "/api/fleet/chunks/{chunk_id}/findings/{finding_id}"): ("get_chunk_finding", PROBLEM_EXCEPTION),
    ("POST", "/api/fleet/chunks/{chunk_id}/decisions"): ("submit_decision", PROBLEM_EXCEPTION),
    ("GET", "/api/fleet/runners/{runner_id}"): ("get_runner", PROBLEM_EXCEPTION),
    ("GET", "/api/fleet/chunks/{chunk_id}/transcript-segments"): (
        "get_lease_transcript_segments",
        "fastapi.exceptions.HTTPException",
    ),
    ("GET", "/api/fleet/chunks/{chunk_id}/garden/proposals/page"): ("get_garden_proposals_page", PROBLEM_EXCEPTION),
    ("GET", "/api/fleet/questions/{question_id}"): ("get_question", PROBLEM_EXCEPTION),
    ("GET", "/api/fleet/chunks/{chunk_id}/artifacts"): ("get_chunk_artifacts", PROBLEM_EXCEPTION),
    ("GET", "/api/fleet/chunks/{chunk_id}/envelope"): ("get_envelope", PROBLEM_EXCEPTION),
    ("POST", "/api/fleet/chunks/{chunk_id}/completions"): ("submit_completion", PROBLEM_EXCEPTION),
}
DIRECT_DISPATCH: dict[tuple[str, str], dict[str, set[str]]] = {
    operation: {HTTP_HANDLER: {f"blizzard.hub.api.fleet.{name} raises {exception}"}}
    for operation, (name, exception) in DIRECT_ENDPOINTS.items()
}
DIRECT_DISPATCH.update(
    {
        operation: {HTTP_HANDLER: {f"blizzard.hub.api.idp.idp_enabled raises {PROBLEM_EXCEPTION}"}}
        for operation in (("GET", "/api/auth/authorize"), ("GET", "/api/auth/jwks.json"))
    }
)
