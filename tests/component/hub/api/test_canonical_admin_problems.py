"""Published admin refusals carry structured data in extensions."""

from pathlib import Path

from tests.support.scaffolding import build_hub


def test_field_and_forge_conflicts_publish_extensions(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, repositories=(), link=False)
    forge = {"slug": "ghe", "kind": "github", "api_base": "https://ghe.example/api/v3"}
    assert hub.client.post("/api/forges", json=forge).status_code == 201
    assert hub.client.post("/api/secrets", json={"name": "gh", "value": "test-token"}).status_code == 201
    credential = {"slug": "gh", "forge": "ghe", "binding": "github.token", "secret": "gh"}
    assert hub.client.post("/api/credentials", json=credential).status_code == 201
    field = hub.client.post(
        "/api/work-sources",
        json={"slug": "bad:slug", "provider": "github", "locator": "acme/demo", "credential": "gh", "forge": "ghe"},
    )
    assert field.status_code == 422
    assert field.headers["content-type"].startswith("application/problem+json")
    assert isinstance(field.json()["detail"], str)
    assert field.json()["errors"][0]["loc"][-1] == "slug"

    conflict = hub.client.post("/api/forges", json=forge)
    assert conflict.status_code == 409
    assert isinstance(conflict.json()["detail"], str)
    assert conflict.json()["slug"] == "ghe"
