"""Source-reviewed producer candidates for the real GET /api/me operation."""

REVIEWED = {
    ("GET", "/api/me"): {
        (
            "winter_fleet.hub.api.me.me",
            "problem_response(authentication_required_problem(instance=request.url.path, detail='not authenticated'))",
        ),
        # This response model is a conservative census candidate, not a refusal.
        (
            "winter_fleet.hub.api.me.me",
            "MeResponse(user_id=identity.user_id, username=identity.username, display_name=identity.display_name, role=role, permissions=[*sorted(permissions)], assignable_roles=[*ASSIGNABLE_ROLES], tenants=[t.tenant for t in held], hub_admin=identity.hub_admin, public_url=config.public_address, grants=[_grant_ref(g) for g in grants], reach=_reach_view(reach), sign_in=mode != AUTH_MODE_NONE)",
        ),
        (
            "winter_fleet.hub.api.problem_rendering.problem_response",
            "JSONResponse(content=content, status_code=problem.status, headers=headers, media_type=PROBLEM_MEDIA_TYPE)",
        ),
    },
}
