"""Canonical problem declarations and their structured extensions."""

from winter_fleet.hub.api import problems, problems_admin
from winter_fleet.hub.api.problem_declarations import HUB_PROBLEM_DECLARATIONS
from winter_fleet.hub.api.problem_rendering import problem_response
from winter_fleet.wire.problem_registry import ALL_PROBLEM_TYPES


def test_declared_problem_schemas_have_required_rfc_members() -> None:
    for declaration in HUB_PROBLEM_DECLARATIONS:
        schema = declaration.model.model_json_schema(mode="serialization")
        properties = schema["properties"]
        assert {"type", "title", "detail", "instance", "status"} <= set(schema["required"])
        assert properties["type"]["const"] in ALL_PROBLEM_TYPES
        assert properties["detail"]["type"] == "string"
        assert properties["status"]["type"] == "integer"


def test_validation_and_admin_extensions_are_not_detail() -> None:
    problem = problems_admin.config_field_invalid_problem("body", "slug", "invalid slug", "invalid", instance="/x")
    assert problem.problem_dump()["detail"] == "invalid slug"
    assert problem.problem_dump()["errors"] == [{"loc": ["body", "slug"], "msg": "invalid slug", "type": "invalid"}]

    forge = problems_admin.forge_origin_taken_problem("already used", "f1", "https://example.test", instance="/x")
    assert forge.problem_dump()["detail"] == "already used"
    assert forge.problem_dump()["holder"] == "f1"
    assert forge.problem_dump()["api_base"] == "https://example.test"

    config = problems.config_document_invalid_problem(
        [{"loc": ["body", "version"], "msg": "bad version", "type": "invalid"}], instance="/x"
    )
    assert config.problem_dump()["errors"][0]["loc"] == ["body", "version"]
    assert isinstance(config.problem_dump()["detail"], str)


def test_render_sanitizes_instance_and_preserves_headers() -> None:
    problem = problems_admin.forge_slug_taken_problem(
        "already used", "forge", instance="https://example.test/a?secret=x"
    )
    response = problem_response(problem, headers={"Retry-After": "5"})
    assert response.status_code == 409
    assert response.headers["retry-after"] == "5"
    assert b'"instance":"/a"' in response.body
    assert b"secret" not in response.body
