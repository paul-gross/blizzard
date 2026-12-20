"""The config CLI's rendering of document refusals."""

from pathlib import Path

import pytest

from tests.support.worker_http import bind_stubs
from winter_fleet.hub.cli import hub as hub_group


@pytest.mark.parametrize("canonical", [True, False])
def test_apply_renders_document_diagnostics(tmp_path: Path, canonical: bool) -> None:
    errors = [
        {"loc": ["body", "work_sources", 1, "provider"], "msg": "unknown provider", "type": "value_error"},
        {"loc": ["body"], "msg": "invalid YAML", "type": "parse_error", "line": 2, "column": 4},
    ]
    body = {
        "type": "urn:blizzard:problem:config-document-invalid",
        "detail": "configuration document invalid" if canonical else errors,
    }
    if canonical:
        body["errors"] = errors

    class Response:
        status_code = 422

        def json(self) -> object:
            return body

    def post(url: str, **kwargs: object) -> Response:
        return Response()

    file = tmp_path / "config.yaml"
    file.write_text("invalid")
    bound = bind_stubs(post=post)
    result = bound.runner.invoke(hub_group, ["config", "apply", str(file)], env={"BZ_HUB_URL": "http://hub.local:8421"})

    assert result.exit_code == 1
    assert "work_sources.1.provider: unknown provider" in result.output
    assert "invalid YAML (line 2, column 4)" in result.output
