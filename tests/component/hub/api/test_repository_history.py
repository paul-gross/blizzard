"""Repository history round-trips through record and configuration doors."""

from pathlib import Path

from tests.support.scaffolding import build_hub


def test_history_record_and_config_round_trip(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, repositories=(), link=False)
    assert hub.client.post("/api/secrets", json={"name": "gh", "value": "v"}).status_code == 201
    forge = {"slug": "enterprise", "kind": "github", "api_base": "https://api.example.test"}
    repo = {
        "slug": "code",
        "forge": "enterprise",
        "owner": "acme",
        "repo": "code",
        "base_branch": "main",
    }
    assert hub.client.post("/api/config/apply", json={"version": 3, "forges": [forge]}).status_code == 200
    credential = hub.client.post(
        "/api/credentials",
        json={"slug": "gh", "forge": "enterprise", "binding": "github.token", "secret": "gh"},
    )
    assert credential.status_code == 201, credential.text
    repo["credential"] = credential.json()["credential_id"]
    created = hub.client.post("/api/repositories", json=repo)
    assert created.status_code == 201, created.text
    assert created.json()["history"] == "any"
    edited = hub.client.patch("/api/repositories/code", json={"history": "linear"})
    assert edited.status_code == 200, edited.text
    assert edited.json()["history"] == "linear"
    assert hub.client.patch("/api/repositories/code", json={"history": "wrong"}).status_code == 422
    assert hub.client.patch("/api/repositories/code", json={"history": None}).status_code == 422
    assert "history" not in hub.client.get("/api/config/export?version=3").json()["repositories"][0]
    document = hub.client.get("/api/config/export/full?version=3").json()
    assert document["repositories"][0]["history"] == "linear"
    document["repositories"][0]["history"] = "single-commit"
    applied = hub.client.post("/api/config/apply", json=document)
    assert applied.status_code == 200, applied.text
    assert hub.client.get("/api/repositories/code").json()["history"] == "single-commit"
    sparse_repo = {k: v for k, v in document["repositories"][0].items() if k != "history"}
    sparse_repo["name"] = "Code"
    sparse = hub.client.post("/api/config/apply", json={"version": 3, "repositories": [sparse_repo]})
    assert sparse.status_code == 200, sparse.text
    assert hub.client.get("/api/repositories/code").json()["history"] == "single-commit"
    assert "history" not in hub.client.get("/api/config/export?version=3").json()["repositories"][0]
    assert hub.client.get("/api/config/export/full?version=3").json()["repositories"][0]["history"] == "single-commit"
    unchanged = hub.client.post("/api/config/apply", json=hub.client.get("/api/config/export/full").json())
    assert unchanged.status_code == 200, unchanged.text
    assert all(outcome["op"] == "unchanged" for outcome in unchanged.json()["outcomes"])
