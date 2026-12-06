"""A whole chunk delivered through the winter provider — the winter twin of the basic-provider landing.

The platform tiers land chunks over the built-in ``basic`` provider; this is the one end-to-end landing whose
subject is the winter binding: a real winter workspace minted around the fixture origins, a runner bound to it with
``provider="winter"``, and the scripted build committing into the worktree winter allocated."""

from __future__ import annotations

import contextlib
import dataclasses
import importlib.metadata
import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

from blizzard.foundation.runner_token_names import HOST_TOKEN_VARIABLE
from blizzard.runner.config import ProjectBinding
from blizzard.runner.hub.internal.token_file import HubTokenFile
from tests.support.fleet_launchers import (
    MOCK_HARNESS_FENCE_VAR,
    REPO,
    drive_until_done,
    git_bare,
    mock_bin_dir,
    run_forge,
    run_hub,
    runner_config,
)
from tests.support.fleet_world import FIXTURE_ENV, REPO_NAME, graph_yaml
from tests.support.host_files import TEST_WORKSPACE_ID, with_workspace, write_host_file
from tests.support.runner_join import held_token
from tests.support.scaffolding import bound_socket, url_of
from tests.winter.support import require_winter_source, winter_binding_gate

pytestmark = [pytest.mark.winter_binding, winter_binding_gate]

_ENV = "e1"


def test_winter_workspace_chunk_lands_through_the_winter_provider(tmp_path: Path) -> None:
    bin_dir = mock_bin_dir()
    if bin_dir is None:
        pytest.skip("no provisioned sibling blizzard-mock worktree (run `winter provision <env>`)")
    source = require_winter_source()

    scratch = tmp_path / "scratch"
    minted = subprocess.run(
        [
            str(bin_dir / "blizzard-mock-fixture"),
            "reset",
            "--env",
            FIXTURE_ENV,
            "--scratch-root",
            str(scratch),
            "--winter-source",
            str(source),
        ],
        capture_output=True,
        text=True,
    )
    assert minted.returncode == 0, f"fixture reset exited {minted.returncode}:\n{minted.stdout}\n{minted.stderr}"
    root = scratch / FIXTURE_ENV
    workspace, origins = root / "workspace", root / "origins"
    bare = origins / f"{REPO_NAME}.git"
    assert (workspace / ".winter" / "config.toml").is_file(), "the fixture was not minted as a winter workspace"
    (workspace / ".blizzard-mock-harness-fence").write_text("winter binding fence marker\n")

    with (
        run_forge(bin_dir, origins) as forge,
        run_hub(tmp_path / "hub", url_of(forge)) as hub,
        contextlib.closing(bound_socket()) as api_socket,
    ):
        graph = hub.post("/api/graphs", json={"definition_yaml": graph_yaml()})
        assert graph.status_code == 201, graph.text
        issue = forge.post(f"/repos/{REPO}/issues", json={"title": "winter landing", "body": "land a change"})
        assert issue.status_code == 201, issue.text
        created = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{issue.json()['number']}"]})
        assert created.status_code == 201, created.text
        chunk_id = created.json()["chunk_id"]
        assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202

        config = with_workspace(
            runner_config(tmp_path / "runner", workspace, bin_dir, url_of(hub), api_socket),
            provider="winter",
            envs=(_ENV,),
            repos=(),
        )
        write_host_file(config)
        fenced = {**os.environ, MOCK_HARNESS_FENCE_VAR: "1"}
        assert drive_until_done(config, api_socket, hub, chunk_id, fenced) == "done"
        assert (workspace / _ENV / REPO_NAME / "LANDED.md").exists()

    assert "LANDED.md" in git_bare(bare, "ls-tree", "-r", "--name-only", "main").split()


@pytest.mark.parametrize("demand", [2, 4])
def test_multi_environment_chunk_lands_with_all_winter_workdirs(tmp_path: Path, demand: int) -> None:
    bin_dir = mock_bin_dir()
    if bin_dir is None:
        pytest.skip("no provisioned sibling blizzard-mock worktree (run `winter provision <env>`)")
    source = require_winter_source()
    scratch = tmp_path / "scratch"
    minted = subprocess.run(
        [
            str(bin_dir / "blizzard-mock-fixture"),
            "reset",
            "--env",
            FIXTURE_ENV,
            "--scratch-root",
            str(scratch),
            "--winter-source",
            str(source),
        ],
        capture_output=True,
        text=True,
    )
    assert minted.returncode == 0, f"fixture reset exited {minted.returncode}:\n{minted.stdout}\n{minted.stderr}"
    root = scratch / FIXTURE_ENV
    workspace, origins = root / "workspace", root / "origins"
    bare = origins / f"{REPO_NAME}.git"
    (workspace / ".blizzard-mock-harness-fence").write_text("winter binding fence marker\n")
    envs = tuple(f"e{i}" for i in range(1, demand + 1))

    graph_definition = yaml.safe_load(graph_yaml())
    build = graph_definition["nodes"]["build"]
    build["prompt"] = (
        "import json, os, pathlib\n"
        f"_evidence = pathlib.Path(os.environ['BLIZZARD_ENV_WORKDIRS'].split(',')[0]) / {REPO_NAME!r} / 'ENVIRONMENTS.json'\n"
        "_evidence.write_text(json.dumps({'ids': os.environ['BLIZZARD_ENV_IDS'].split(','), "
        "'workdirs': os.environ['BLIZZARD_ENV_WORKDIRS'].split(',')}))\n"
        + build["prompt"].replace(
            '"--repo", repo,', '"--env", os.environ["BLIZZARD_ENV_IDS"].split(",")[0], "--repo", repo,'
        )
    )

    with (
        run_forge(bin_dir, origins) as forge,
        run_hub(tmp_path / "hub", url_of(forge)) as hub,
        contextlib.closing(bound_socket()) as api_socket,
    ):
        graph = hub.post("/api/graphs", json={"definition_yaml": yaml.safe_dump(graph_definition, sort_keys=False)})
        assert graph.status_code == 201, graph.text
        issue = forge.post(f"/repos/{REPO}/issues", json={"title": "multi winter landing", "body": "land a change"})
        assert issue.status_code == 201, issue.text
        created = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{issue.json()['number']}"]})
        assert created.status_code == 201, created.text
        chunk_id = created.json()["chunk_id"]
        edited = hub.patch(f"/api/chunks/{chunk_id}", json={"environments_wanted": demand})
        assert edited.status_code == 202, edited.text
        assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
        queue = hub.get("/api/queue").json()["entries"]
        assert next(entry for entry in queue if entry["chunk_id"] == chunk_id)["environments_wanted"] == demand

        config = with_workspace(
            runner_config(tmp_path / "runner", workspace, bin_dir, url_of(hub), api_socket),
            provider="winter",
            envs=envs,
            max_environments=demand,
            repos=(),
        )
        config = dataclasses.replace(config, bindings=(ProjectBinding("default", TEST_WORKSPACE_ID),))
        write_host_file(config)
        host_token = HubTokenFile.of(tmp_path / "runner", HOST_TOKEN_VARIABLE).held()
        assert host_token, "runner init did not register a host"
        hosts = hub.get("/api/hosts")
        assert hosts.status_code == 200, hosts.text
        host = next(host for host in hosts.json()["hosts"] if config.runner_id in host["runner_ids"])
        report = hub.post(
            "/api/fleet/host",
            headers={"Authorization": f"Bearer {host_token}"},
            json={
                "workspaces": [{"workspace_id": TEST_WORKSPACE_ID, "env_capacity": demand, "claim_limit": demand}],
                "subscriptions": [{"slug": "anthropic", "name": "Anthropic", "provider": "anthropic"}],
            },
        )
        assert report.status_code == 200, report.text
        host_detail = hub.get(f"/api/hosts/{host['host_id']}")
        assert host_detail.status_code == 200, host_detail.text
        assert (
            next(w for w in host_detail.json()["workspaces"] if w["workspace_id"] == TEST_WORKSPACE_ID)["claim_limit"]
            == demand
        )
        registration = hub.post(
            "/api/fleet/runners",
            headers={"Authorization": f"Bearer {held_token(tmp_path / 'runner')}"},
            json={
                "workspace_id": TEST_WORKSPACE_ID,
                "env_capacity": demand,
                "bindings": [{"project": "default", "workspace_id": TEST_WORKSPACE_ID}],
                "capabilities": [{"harness_id": "claude", "default": True}],
                "version": importlib.metadata.version("blizzard"),
            },
        )
        assert registration.status_code == 201, registration.text
        peek_request = {
            "capabilities": [{"harness_id": "claude", "default": True}],
            "repository_targets": True,
        }
        runner_headers = {"Authorization": f"Bearer {held_token(tmp_path / 'runner')}"}
        peek = hub.post("/api/fleet/queue/peek", headers=runner_headers, json=peek_request)
        assert peek.status_code == 200, peek.text
        assert any(entry["chunk_id"] == chunk_id for entry in peek.json()["entries"]), peek.text
        fenced = {**os.environ, MOCK_HARNESS_FENCE_VAR: "1"}
        status = drive_until_done(config, api_socket, hub, chunk_id, fenced)
        if status != "done":
            peek = hub.post("/api/fleet/queue/peek", headers=runner_headers, json=peek_request)
            runner = hub.get(f"/api/fleet/runners/{config.runner_id}", headers=runner_headers)
            host_detail = hub.get(f"/api/hosts/{host['host_id']}")
            pytest.fail(f"chunk {status}; peek={peek.text}; runner={runner.text}; host={host_detail.text}")

    evidence = json.loads(git_bare(bare, "show", "main:ENVIRONMENTS.json"))
    assert set(evidence["ids"]) == set(envs)
    assert len(evidence["ids"]) == demand
    assert set(evidence["workdirs"]) == {str(workspace / env) for env in envs}
    for env in envs:
        assert (workspace / env / REPO_NAME / "README.md").is_file()
    assert "LANDED.md" in git_bare(bare, "ls-tree", "-r", "--name-only", "main").split()
