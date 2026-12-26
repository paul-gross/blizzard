"""``blizzard hub source`` and ``blizzard hub config changes`` (component tier) — a real
``build_hosted_app`` the commands' requests are routed into, headers included, so the
recorded door is the CLI's own."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx2
import pytest
from fastapi.testclient import TestClient

from tests.support.config_inputs import build_hosted_hub_app, init_hub
from tests.support.worker_http import Bound, bind_stubs
from winter_fleet.hub.cli import hub as hub_group

_HUB = "http://hub.local:8421"
_SENTINEL = "tok-planted-840"
_ON_GITHUB = ["--provider", "github", "--forge", "github"]


_bound: dict[str, Bound] = {}
"""The collaborators the ``client`` fixture bound over its in-process app, for the invokers below."""


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    config = init_hub(tmp_path / "hub")
    with TestClient(build_hosted_hub_app(config)) as c:

        def forward(method: str, url: str, *, timeout: float, **kwargs: Any) -> httpx2.Response:
            return c.request(method.upper(), urlsplit(url).path, **kwargs)

        _bound["hub"] = bind_stubs(request=forward)
        yield c


def _cli(group: str, args: list[str], *, stdin: str | None = None):
    """Run one ``hub`` verb. Its ``output`` interleaves stdout with stderr, where the hosted app's sweeps log
    while the verb runs, so a ``--json`` payload is parsed from ``stdout`` alone."""
    return _bound["hub"].runner.invoke(hub_group, [group, *args], input=stdin, env={"BZ_HUB_URL": _HUB})


def _source(args: list[str]):
    return _cli("source", args)


def _seed_forges() -> None:
    for slug, api_base in (("github", "https://api.github.com"), ("ghe-example", "https://ghe.example/api/v3")):
        created = _cli("forge", ["create", slug, "--kind", "github", "--api-base", api_base])
        assert created.exit_code == 0, created.output


def _seed_credential(slug: str, forge: str) -> None:
    """The ``github.token`` credential ``slug`` on ``forge``, reading the secret ``gh-demo``."""
    created = _cli("credential", ["create", slug, "--forge", forge, "--binding", "github.token", "--secret", "gh-demo"])
    assert created.exit_code == 0, created.output


def _seed_github() -> None:
    """The secret ``gh-demo``, both forges, and the credential ``gh`` on ``github`` that reads it."""
    assert _cli("secret", ["create", "gh-demo"], stdin=_SENTINEL).exit_code == 0
    _seed_forges()
    _seed_credential("gh", "github")


def _seed(client: TestClient) -> None:
    _seed_github()
    created = _source(["create", "demo", *_ON_GITHUB, "--locator", "acme/demo", "--credential", "gh"])
    assert created.exit_code == 0, created.output


def test_create_list_and_show_with_and_without_json(client: TestClient) -> None:
    _seed(client)

    listed = _source(["list"])
    assert "hub  built-in" in listed.output
    rows = json.loads(_source(["list", "--json"]).stdout)
    assert rows == client.get("/api/work-sources").json()["sources"]
    assert {r["slug"] for r in rows} == {"hub", "demo"}
    source_id = next(r["work_source_id"] for r in rows if r["slug"] == "demo")
    assert f"demo  demo  {source_id}  r1  enabled  github  acme/demo" in listed.output
    shown = _source(["get", "demo"])
    assert "demo  demo  revision 1" in shown.output
    assert f"id {source_id}" in shown.output
    assert "credential gh" in shown.output
    assert json.loads(_source(["get", "demo", "--json"]).stdout)["revision"] == 1
    assert json.loads(_source(["get", source_id, "--json"]).stdout)["slug"] == "demo"
    assert _source(["get", "nope"]).exit_code != 0


def test_create_takes_a_slug_and_a_name_and_edit_renames(client: TestClient) -> None:
    _seed_github()
    created = _source(["create", "acme", "--name", "Acme", *_ON_GITHUB, "--locator", "acme/a", "--credential", "gh"])
    assert created.exit_code == 0, created.output
    assert "work source acme created at revision 1 — id wsrc_" in created.output
    renamed = _source(["edit", "acme", "--slug", "acme-core", "--name", "Acme core"])
    assert renamed.exit_code == 0, renamed.output
    assert "work source acme-core is at revision 2" in renamed.output
    assert "acme-core  Acme core  revision 2" in _source(["get", "acme"]).output
    assert _source(["edit", "acme-core", "--slug", "hub"]).exit_code != 0
    refused = _source(["create", "hub", *_ON_GITHUB, "--locator", "acme/h", "--credential", "gh"])
    assert refused.exit_code != 0


def test_edit_sets_and_refuses_a_stale_if_match_and_a_secret(client: TestClient) -> None:
    _seed(client)
    _seed_credential("ghe", "ghe-example")

    assert "revision 2" in _source(["edit", "demo", "--forge", "ghe-example", "--credential", "ghe"]).output
    assert "revision 3" in _source(["edit", "demo", "--forge", "github", "--credential", "gh"]).output
    assert json.loads(_source(["get", "demo", "--json"]).stdout)["forge_slug"] == "github"
    stale = _source(["edit", "demo", "--if-match", "1", "--no-annotate"])
    assert stale.exit_code != 0
    assert "revision 3" in stale.output
    assert _source(["edit", "demo"]).exit_code != 0
    for old, refusal in (
        (["--secret", "gh-demo"], "No such option"),
        (["--clear", "secret"], "'secret' is not one of"),
    ):
        refused = _source(["edit", "demo", *old])
        assert refused.exit_code == 2
        assert refusal in refused.output
    assert _source(["edit", "hub", "--annotate"]).exit_code != 0


def test_the_hold_and_timeout_are_set_on_create_and_edit_shown_by_get_and_cleared(client: TestClient) -> None:
    _seed_github()
    created = _source(
        [
            "create",
            "demo",
            *_ON_GITHUB,
            "--locator",
            "acme/demo",
            "--credential",
            "gh",
            "--held-for",
            "0",
            "--timeout",
            "2.5",
        ]
    )
    assert created.exit_code == 0, created.output
    stored = client.get("/api/work-sources/demo").json()
    assert (stored["held_for_seconds"], stored["timeout_seconds"]) == (0, 2.5)
    assert "held for 0s  timeout 2.5s" in _source(["get", "demo"]).output

    edited = _source(["edit", "demo", "--held-for", "60", "--timeout", "10"])
    assert edited.exit_code == 0, edited.output
    stored = client.get("/api/work-sources/demo").json()
    assert (stored["held_for_seconds"], stored["timeout_seconds"]) == (60, 10.0)

    cleared = _source(["edit", "demo", "--clear", "held-for", "--clear", "timeout"])
    assert cleared.exit_code == 0, cleared.output
    stored = client.get("/api/work-sources/demo").json()
    assert (stored["held_for_seconds"], stored["timeout_seconds"]) == (None, None)
    assert "held for" not in _source(["get", "demo"]).output

    contradicted = _source(["edit", "demo", "--timeout", "5", "--clear", "timeout"])
    assert contradicted.exit_code == 2
    assert "--timeout and --clear timeout contradict" in contradicted.output
    assert _source(["edit", "demo", "--held-for", "-1"]).exit_code == 2


@pytest.mark.parametrize("timeout", ["0", "-1", "nan", "inf"])
def test_a_timeout_not_above_zero_or_not_finite_is_refused_before_any_request(client: TestClient, timeout: str) -> None:
    _seed(client)

    refused = _source(["edit", "demo", "--timeout", timeout])

    assert refused.exit_code == 2, refused.output
    assert "Invalid value for '--timeout'" in refused.output
    assert client.get("/api/work-sources/demo").json()["timeout_seconds"] is None


def test_retire_and_enable_and_the_secret_reference_guard(client: TestClient) -> None:
    _seed(client)

    refused = _cli("secret", ["retire", "gh-demo"])
    assert refused.exit_code != 0
    assert "work_source demo" in refused.output
    assert "work_source demo" in _cli("secret", ["get", "gh-demo"]).output
    source_id = json.loads(_source(["get", "demo", "--json"]).stdout)["work_source_id"]
    assert json.loads(_cli("secret", ["get", "gh-demo", "--json"]).stdout)["references"][1:] == [
        {"kind": "work_source", "key": source_id, "label": "demo"}
    ]

    assert "retired" in _source(["retire", "demo"]).output
    assert "demo" not in _source(["list"]).output
    assert "demo" in _source(["list", "--include-retired"]).output
    clash = _source(["create", "demo2", *_ON_GITHUB, "--locator", "acme/demo", "--credential", "gh"])
    assert clash.exit_code != 0
    assert "demo" in clash.output
    assert "enabled" in _source(["enable", "demo"]).output


def test_config_changes_carry_the_cli_door_and_no_secret_value(client: TestClient) -> None:
    _seed(client)
    client.patch("/api/work-sources/demo", json={"annotate": True})

    text = _cli("config", ["changes"])
    assert text.exit_code == 0, text.output
    lines = text.output.strip().splitlines()
    assert "api  work_source demo  r2  edit  annotate" in lines[0]
    assert "cli  work_source demo  r1  create" in lines[1]
    assert "cli  credential gh  r1  create" in lines[2]
    assert "cli  forge ghe-example  r1  create" in lines[3]
    assert "cli  forge github  r1  create" in lines[4]
    assert "cli  secret gh-demo  r1  create" in lines[5]
    assert _SENTINEL not in text.output

    raw = json.loads(_cli("config", ["changes", "--json", "--kind", "secret", "--all"]).stdout)
    assert [(c["door"], c["record_key"]) for c in raw["changes"]] == [("cli", "gh-demo")]
    assert _SENTINEL not in json.dumps(raw)
    assert "no configuration changes" in _cli("config", ["changes", "--key", "absent"]).output


# --- config apply and export --------------------------------------------------------

_APPLY_YAML = """\
version: 3
secrets: [gh-demo]
forges:
  - {slug: github, kind: github, api_base: "https://api.github.com"}
credentials:
  - {slug: gh, forge: github, binding: github.token, secret: gh-demo}
work_sources:
  - {slug: demo, provider: github, locator: acme/demo, forge: github, credential: gh}
repositories:
  - {slug: blizzard, forge: github, owner: acme, repo: blizzard, base_branch: master, credential: gh}
"""


def _config(args: list[str]):
    return _cli("config", args)


def _lines(output: str, op: str) -> list[str]:
    return [line for line in output.splitlines() if line.startswith(op + " ")]


def _changes_count() -> int:
    return len(json.loads(_config(["changes", "--all", "--json"]).stdout)["changes"])


def test_yaml_yml_and_json_files_apply(client: TestClient, tmp_path: Path) -> None:
    assert _cli("secret", ["create", "gh-demo"], stdin=_SENTINEL).exit_code == 0
    as_json = {
        "version": 3,
        "work_sources": [
            {"slug": "from-json", "provider": "github", "locator": "acme/j", "forge": "github", "credential": "gh"}
        ],
    }
    (tmp_path / "a.yaml").write_text(_APPLY_YAML)
    (tmp_path / "b.json").write_text(json.dumps(as_json))
    (tmp_path / "c.yml").write_text(_APPLY_YAML)
    first = _config(["apply", str(tmp_path / "a.yaml")])
    assert first.exit_code == 0, first.output
    assert len(_lines(first.output, "create")) == 4
    from_json = _config(["apply", str(tmp_path / "b.json")])
    assert from_json.exit_code == 0, from_json.output
    assert len(_lines(from_json.output, "create")) == 1
    from_yml = _config(["apply", str(tmp_path / "c.yml")])
    assert from_yml.exit_code == 0, from_yml.output
    assert len(_lines(from_yml.output, "unchanged")) == 4


def test_an_unknown_extension_is_refused_before_any_request(client: TestClient, tmp_path: Path) -> None:
    path = tmp_path / "doc.txt"
    path.write_text(_APPLY_YAML)
    before = _changes_count()
    result = _config(["apply", str(path)])
    assert result.exit_code != 0
    assert ".yaml" in result.output and ".json" in result.output
    assert _changes_count() == before


def test_a_dry_run_prints_the_outcome_and_writes_nothing(client: TestClient, tmp_path: Path) -> None:
    assert _cli("secret", ["create", "gh-demo"], stdin=_SENTINEL).exit_code == 0
    path = tmp_path / "cfg.yaml"
    path.write_text(_APPLY_YAML)
    before = _changes_count()
    dry = _config(["apply", str(path), "--dry-run"])
    assert dry.exit_code == 0, dry.output
    assert len(_lines(dry.output, "create")) == 4
    assert _changes_count() == before
    real = _config(["apply", str(path)])
    assert _lines(real.output, "create") == _lines(dry.output, "create")
    rows = json.loads(_config(["changes", "--json"]).stdout)["changes"][:2]
    assert {r["door"] for r in rows} == {"apply"}
    assert len({r["apply_id"] for r in rows}) == 1


def test_an_exported_document_applies_back_as_all_unchanged(client: TestClient, tmp_path: Path) -> None:
    assert _cli("secret", ["create", "gh-demo"], stdin=_SENTINEL).exit_code == 0
    path = tmp_path / "cfg.yaml"
    path.write_text(_APPLY_YAML)
    assert _config(["apply", str(path)]).exit_code == 0
    slug = client.get("/api/config/export").json()["repositories"][0]["slug"]
    assert client.patch(f"/api/repositories/{slug}", json={"history": "linear"}).status_code == 200
    before = _changes_count()
    for fmt, suffix in (("yaml", "yaml"), ("json", "json")):
        exported = _config(["export", "--format", fmt])
        assert exported.exit_code == 0, exported.output
        if fmt == "json":
            assert json.loads(exported.stdout)["repositories"][0]["history"] == "linear"
        out = tmp_path / f"out.{suffix}"
        out.write_text(exported.stdout)
        replay = _config(["apply", str(out)])
        assert replay.exit_code == 0, replay.output
        unchanged = _lines(replay.output, "unchanged")
        assert len(unchanged) == 8 and not _lines(replay.output, "create")
        assert any(line.split()[1:] == ["project", "default"] for line in unchanged)
        assert any(line.split()[1:] == ["forge", "github"] for line in unchanged)
        assert any(line.split()[1:] == ["urgency", "standard"] for line in unchanged)
    assert json.loads(_config(["export", "--format", "json"]).stdout)["version"] == 3
    assert _changes_count() == before


@pytest.mark.parametrize(
    ("body", "falls_back"),
    [
        ({"detail": "Not Found"}, True),
        ({"type": "urn:blizzard:problem:other", "detail": "typed refusal"}, False),
        ({"detail": {"code": "other", "message": "legacy refusal"}}, False),
    ],
)
def test_export_falls_back_only_when_a_fuller_route_is_missing(
    client: TestClient, body: dict[str, object], falls_back: bool
) -> None:
    calls: list[str] = []
    lacking: set[str] = set()

    def forward(method: str, url: str, *, timeout: float, **kwargs: Any) -> httpx2.Response:
        path = urlsplit(url).path
        calls.append(path)
        if path in lacking:
            return httpx2.Response(404, json=body, request=httpx2.Request(method, url))
        return client.request(method.upper(), path, **kwargs)

    _bound["hub"] = bind_stubs(request=forward)
    routes = ["/api/config/export/complete", "/api/config/export/full", "/api/config/export"]
    for older in (1, 2):
        calls.clear()
        lacking.update(routes[:older])
        result = _config(["export", "--format", "json"])
        assert (result.exit_code == 0) is falls_back
        assert calls == (routes[: older + 1] if falls_back else routes[:1])
        if falls_back:
            assert json.loads(result.stdout)["version"] == 3
        else:
            assert "refusal" in result.output


def test_a_refused_apply_reports_the_hub_s_refusal(client: TestClient, tmp_path: Path) -> None:
    path = tmp_path / "cfg.yaml"
    path.write_text(_APPLY_YAML)
    result = _config(["apply", str(path)])
    assert result.exit_code != 0
    assert "secrets.0: secret gh-demo is unknown" in result.output


def test_a_source_names_its_forge_by_forge_and_the_hub_refuses_one_naming_none(client: TestClient) -> None:
    _seed(client)
    _seed_credential("ghe", "ghe-example")
    moved = _source(["edit", "demo", "--forge", "ghe-example", "--credential", "ghe"])
    assert moved.exit_code == 0, moved.output
    assert "forge ghe-example" in _source(["get", "demo"]).output

    neither = _source(["create", "other", "--provider", "github", "--locator", "acme/o", "--credential", "gh"])
    assert neither.exit_code == 1
    assert client.get("/api/work-sources/other").status_code == 404
    for old in (["--api-base", "https://ghe.example/api/v3"], ["--web-base", "https://ghe.example"]):
        refused = _source(["edit", "demo", *old])
        assert refused.exit_code == 2
        assert "No such option" in refused.output
    assert _source(["edit", "demo", "--clear", "api-base"]).exit_code == 2


def test_an_export_of_version_3_prints_a_version_3_document_that_applies_back_unchanged(
    client: TestClient, tmp_path: Path
) -> None:
    assert _cli("secret", ["create", "gh-demo"], stdin=_SENTINEL).exit_code == 0
    path = tmp_path / "cfg.yaml"
    path.write_text(_APPLY_YAML)
    assert _config(["apply", str(path)]).exit_code == 0

    exported = _config(["export", "--version", "3", "--format", "json"])

    assert exported.exit_code == 0, exported.output
    document = json.loads(exported.stdout)
    assert document["version"] == 3
    assert [c["secret"] for c in document["credentials"]] == ["gh-demo"]
    assert {r["credential"] for r in document["repositories"]} == {document["credentials"][0]["slug"]}
    out = tmp_path / "v3.json"
    out.write_text(exported.stdout)
    replay = _config(["apply", str(out)])
    assert replay.exit_code == 0, replay.output
    assert not _lines(replay.output, "create") and not _lines(replay.output, "edit")


@pytest.mark.parametrize("version", ["1", "2"])
def test_an_export_of_a_retired_version_prints_the_hubs_refusal(client: TestClient, version: str) -> None:
    refused = _config(["export", "--version", version])
    assert refused.exit_code != 0
    assert f"version {version} is not read; send a version 3 document" in refused.output
