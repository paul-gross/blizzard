"""Reviewed registrations conservatively considered for each runner operation."""

HANDLERS = set(
    """\
winter_fleet.foundation.flags.flags.FlagOffError -> winter_fleet.hub.api.flag_guard.refuse_flag_off 5b1021b94dba42048e1c91b5a90cc69a8a039853f816bdf4f4f0611498bd410a
winter_fleet.foundation.flags.flags.FlagOffError -> winter_fleet.hub.api.flag_guard.refuse_flag_off transitive a811d95f75ce90cadb4ef6fc89164d907137014a6791d1f135f4b75a5e84bbad
winter_fleet.foundation.registry.interface.ServiceAbsent -> winter_fleet.hub.api.resolution.refuse_absent_service f0fe68b143db3a1998dd859112dc90b4c945664b3a6058f39dcaf549869269dd
winter_fleet.foundation.registry.interface.ServiceAbsent -> winter_fleet.hub.api.resolution.refuse_absent_service transitive 3a2131afb96f9e4e26dbd3a3e456cf0bfdbff19023e020f4658102f65288fe25
winter_fleet.hub.auth.memberships.MembershipRoleRefused -> winter_fleet.hub.api.members.refuse_membership_role c5ec0de2e41c981c628394954d27178b02f1ec0e121a94f4a2edc14bef0da5b6
winter_fleet.hub.domain.config.work_sources.BuiltInWorkSource -> winter_fleet.hub.api.work_source_params.refuse_built_in_work_source 06d3d22277234cf8e5d83a2f040b667a254c6684a40060d2db097517a46dc8ba
winter_fleet.hub.domain.projects.model.ProjectRequired -> winter_fleet.hub.api.project_params.refuse_project_required c7fe8991183e3ca1aa5ac6854e00b83b795769d7dca368c5dcb4a71378e36122
winter_fleet.hub.domain.projects.model.ProjectRequired -> winter_fleet.hub.api.project_params.refuse_project_required transitive 8e4799329b215317906f38c9b04cf02386f5431233e128ae706f5f81bce379fb
winter_fleet.hub.domain.runners.host.HostRetired -> winter_fleet.hub.app._refuse_retired_host 730639be1f8c671f92139521f68c1279ba86182b05a29fd2ca699ccee0cb6238
winter_fleet.hub.domain.runners.host.HostRetired -> winter_fleet.hub.app._refuse_retired_host transitive e3068d66a017abfaaaef49d4f1d5f8cbcf706cefb6a23a8c407ebaaaeee7bc44
winter_fleet.hub.domain.runners.registration.RunnerRetired -> winter_fleet.hub.app._refuse_retired_runner e477618eac8c66823e63731fb522db3d7b126a1069868157cdb57571a3639ee5
winter_fleet.hub.domain.runners.registration.RunnerRetired -> winter_fleet.hub.app._refuse_retired_runner transitive d97c476b14f9847ba28e76ff18b1e14e70c66980432f38354e662dae0db92acb
winter_fleet.hub.tenancy.TenantClosed -> winter_fleet.hub.api.auth_session.refuse_closed_tenant 577d924ea286425d1b8aebb006e391cdd0a1fd24efe8da70d288dd74c63cf17f
winter_fleet.hub.tenancy.TenantClosed -> winter_fleet.hub.api.auth_session.refuse_closed_tenant transitive f24115d5579fbecef928c323838f20e4cca3da42cc25233c2e0340fafc692866
winter_fleet.hub.tenancy.UnknownTenant -> winter_fleet.hub.api.auth_session.refuse_closed_tenant 577d924ea286425d1b8aebb006e391cdd0a1fd24efe8da70d288dd74c63cf17f
winter_fleet.hub.tenancy.UnknownTenant -> winter_fleet.hub.api.auth_session.refuse_closed_tenant transitive f24115d5579fbecef928c323838f20e4cca3da42cc25233c2e0340fafc692866
builtins.Exception -> winter_fleet.hub.app._log_unhandled_request_error bf75524aa16fd475a8bad9482dc6c99f85eb78f6e21ba90831afa42d016945c2
builtins.Exception -> winter_fleet.hub.app._log_unhandled_request_error transitive ab53d33831ab6262733457128962f6aa20a672ba740087a2abd09e597e3a643c
fastapi.exceptions.RequestValidationError -> winter_fleet.hub.app._validation_error ec35dbd53feccdad334301e4a7afb30a7a0e8800fc58c7cb35453bb871a1229e
fastapi.exceptions.RequestValidationError -> winter_fleet.hub.app._validation_error transitive 2180ae7415f3dec416be7ace6d937c1b55d0413da94f7cf8d6c4cafbcdbd6259
fastapi.exceptions.WebSocketRequestValidationError -> fastapi.exception_handlers.websocket_request_validation_exception_handler 32773212f2be401c23e7d840347d435f9498bb340584921433d4b18aa2b229d6
starlette.exceptions.HTTPException -> winter_fleet.hub.api.problem_exceptions.problem_http_exception b7a7604130ccac17c4e52f4a950fead605e0d4b271b0e4dc2ddd0d4f5ce34075
starlette.exceptions.HTTPException -> winter_fleet.hub.api.problem_exceptions.problem_http_exception transitive e550ac9533164fb49750402e4731f90dbea1be368ef2402ffcccbf2556e110d2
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
PUT /api/fleet/host/mark/icon
PUT /api/fleet/runners/{runner_id}/mark/icon
POST /api/fleet/host/runners
POST /api/fleet/host/runners/{runner_id}/retire
POST /api/fleet/queue/peek
POST /api/fleet/routes
POST /api/fleet/sign-ins/confirm
POST /api/fleet/runners
POST /api/fleet/transcripts
POST /api/hosts
POST /api/fleet/chunks/{chunk_id}/artifact-check
POST /api/fleet/chunks/{chunk_id}/check-plan
""".splitlines()
    for method, _, path in [line.partition(" ")]
}

HTTP_HANDLER = "winter_fleet.hub.api.problem_exceptions.problem_http_exception"
PROBLEM_EXCEPTION = "winter_fleet.hub.api.problem_exceptions.ProblemHTTPException"
DIRECT_ENDPOINTS = {
    ("POST", "/api/fleet/chunks/{chunk_id}/check-plan"): ("check_plan", PROBLEM_EXCEPTION),
    ("POST", "/api/fleet/chunks/{chunk_id}/artifact-check"): ("check_artifact", PROBLEM_EXCEPTION),
    ("POST", "/api/fleet/chunks/{chunk_id}/hub-advance"): ("hub_advance", PROBLEM_EXCEPTION),
    ("GET", "/api/fleet/chunks/{chunk_id}/findings/{finding_id}"): ("get_chunk_finding", PROBLEM_EXCEPTION),
    ("POST", "/api/fleet/chunks/{chunk_id}/decisions"): ("submit_decision", PROBLEM_EXCEPTION),
    ("GET", "/api/fleet/runners/{runner_id}"): ("get_runner", PROBLEM_EXCEPTION),
    ("PUT", "/api/fleet/runners/{runner_id}/mark/icon"): ("upload_runner_mark_icon", PROBLEM_EXCEPTION),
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
    operation: {HTTP_HANDLER: {f"winter_fleet.hub.api.fleet.{name} raises {exception}"}}
    for operation, (name, exception) in DIRECT_ENDPOINTS.items()
}
DIRECT_DISPATCH.update(
    {
        operation: {HTTP_HANDLER: {f"winter_fleet.hub.api.idp.idp_enabled raises {PROBLEM_EXCEPTION}"}}
        for operation in (("GET", "/api/auth/authorize"), ("GET", "/api/auth/jwks.json"))
    }
)
#: A host's runner placement is reached by a runner's host, and its gate refuses a machine credential directly.
DIRECT_DISPATCH[("POST", "/api/hosts")] = {
    HTTP_HANDLER: {f"winter_fleet.hub.api.access.request_access raises {PROBLEM_EXCEPTION}"}
}
