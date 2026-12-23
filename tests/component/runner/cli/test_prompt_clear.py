"""``winter-fleet runner prompt clear`` and ``install`` — the workspace record's prompt settings written through a running
host or into a stopped host's store."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import Result
from pydantic import TypeAdapter

from tests.support.host_files import load_runner_config
from tests.support.runner_cli_home import init_runner_home, serve_local_api
from tests.support.runner_init_fakes import init_runner
from tests.support.worker_http import bind_local_only
from winter_fleet.cli.collaborators import Response
from winter_fleet.cli.main import blizzard, services
from winter_fleet.runner.cli import prompt
from winter_fleet.runner.cli import runner as runner_group
from winter_fleet.runner.cli.daemon import RunnerDaemon
from winter_fleet.runner.harness.workspace_prompts import PACKAGED, WORKSPACE_PROMPT_FILENAME
from winter_fleet.wire.runner_host import HostWorkspaceListResponse, HostWorkspaceView

pytestmark = [pytest.mark.usefixtures("short_host_sockets"), pytest.mark.usefixtures("hub_without_sign_in")]


def _run(*args: str) -> Result:
    return bind_local_only().runner.invoke(blizzard, ["runner", *args])


def _set_prompt(root: Path) -> None:
    workspace_id = load_runner_config(root).home_workspace.id
    result = _run("workspace", "edit", workspace_id, 'prompt="A STANDING PROMPT"', "--dir", str(root))
    assert result.exit_code == 0, result.output


def test_clear_on_a_running_host_goes_through_it(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    _set_prompt(root)
    assert "from inline prompt" in _run("prompt", "status", "--dir", str(root)).output

    with serve_local_api(root):
        cleared = _run("prompt", "clear", "--dir", str(root))

    assert cleared.exit_code == 0, cleared.output
    assert "through the running host" in cleared.output
    assert "from none" in _run("prompt", "status", "--dir", str(root)).output


def test_clear_on_a_stopped_host_writes_its_store(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    _set_prompt(root)

    cleared = _run("prompt", "clear", "--dir", str(root))

    assert cleared.exit_code == 0, cleared.output
    assert "stopped host's store" in cleared.output
    assert "from none" in _run("prompt", "status", "--dir", str(root)).output


def test_the_prompt_verbs_address_a_workspace_only_the_store_holds(tmp_path: Path) -> None:
    root = tmp_path / "runner"
    assert init_runner().invoke(runner_group, ["init", str(root)]).exit_code == 0
    created = _run("workspace", "create", "ws-store", f'root="{tmp_path / "ws"}"', 'prompt="STORE"', "--dir", str(root))
    assert created.exit_code == 0, created.output

    status = _run("prompt", "status", "--dir", str(root))
    assert status.exit_code == 0, status.output
    assert "5 characters, from inline prompt" in status.output

    sample = PACKAGED.names[0]
    installed = _run("prompt", "install", sample, "--dir", str(root))
    assert installed.exit_code == 0, installed.output
    shown = _run("workspace", "get", "ws-store", "--dir", str(root))
    assert str(root / WORKSPACE_PROMPT_FILENAME) in shown.output and "STORE" not in shown.output
    assert _run("prompt", "diff", sample, "--dir", str(root)).exit_code == 0


def test_the_prompt_verbs_refuse_a_host_holding_no_workspace(tmp_path: Path) -> None:
    root = tmp_path / "runner"
    assert init_runner().invoke(runner_group, ["init", str(root)]).exit_code == 0

    status = _run("prompt", "status", "--dir", str(root))

    assert status.exit_code == 1 and "holds no active workspace" in status.output


def test_a_reinstall_over_the_copy_the_record_names_moves_the_record(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    sample = PACKAGED.names[0]
    workspace_id = load_runner_config(root).home_workspace.id
    assert _run("prompt", "install", sample, "--dir", str(root)).exit_code == 0
    first = json.loads(_run("workspace", "get", workspace_id, "--dir", str(root)).stdout)

    again = _run("prompt", "install", sample, "--force", "--dir", str(root))

    assert again.exit_code == 0, again.output
    assert "nothing was written" not in again.output
    second = json.loads(_run("workspace", "get", workspace_id, "--dir", str(root)).stdout)
    assert second["revision"] == first["revision"] + 2
    assert second["settings"] == first["settings"]


def test_install_on_a_running_host_goes_through_it(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    _set_prompt(root)  # a running host has seeded its file's workspaces into records
    workspace_id = load_runner_config(root).home_workspace.id
    sample = PACKAGED.names[0]

    with serve_local_api(root):
        installed = _run("prompt", "install", sample, "--dir", str(root))
        shown = _run("workspace", "get", workspace_id, "--dir", str(root))

    assert installed.exit_code == 0, installed.output
    assert "through the running host" in installed.output
    assert f"installed sample {sample} to {root / WORKSPACE_PROMPT_FILENAME}" in installed.output
    assert json.loads(shown.stdout)["settings"]["prompt_file"] == str(root / WORKSPACE_PROMPT_FILENAME)
    assert _run("prompt", "diff", sample, "--dir", str(root)).exit_code == 0


def test_install_on_a_running_host_addresses_a_workspace_only_its_store_holds(tmp_path: Path) -> None:
    root = tmp_path / "runner"
    assert init_runner().invoke(runner_group, ["init", str(root)]).exit_code == 0
    created = _run("workspace", "create", "ws-store", f'root="{tmp_path / "ws"}"', "--dir", str(root))
    assert created.exit_code == 0, created.output

    with serve_local_api(root):
        installed = _run("prompt", "install", PACKAGED.names[0], "--dir", str(root))
        shown = _run("workspace", "get", "ws-store", "--dir", str(root))

    assert installed.exit_code == 0, installed.output
    assert json.loads(shown.stdout)["settings"]["prompt_file"] == str(root / WORKSPACE_PROMPT_FILENAME)


def test_install_over_a_copy_on_a_running_host_is_refused_without_force(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    _set_prompt(root)
    (root / WORKSPACE_PROMPT_FILENAME).write_text("FORKED")

    with serve_local_api(root):
        refused = _run("prompt", "install", PACKAGED.names[0], "--dir", str(root))

    assert refused.exit_code == 1
    assert "already exists — pass --force to overwrite it" in refused.output
    assert (root / WORKSPACE_PROMPT_FILENAME).read_text() == "FORKED"


def test_a_refused_clear_over_the_runner_url_prints_the_hosts_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    served = init_runner_home(tmp_path)
    monkeypatch.setenv("BZ_RUNNER_DIR", str(served))
    listed = prompt.read_answer

    def stale(daemon: RunnerDaemon, response: Response, adapter: TypeAdapter[Any], what: str) -> tuple[Any, Any]:
        # The workspace listing gone stale before the write: it names a workspace the host no longer holds.
        raw, value = listed(daemon, response, adapter, what)
        if what == "list workspaces":
            value = HostWorkspaceListResponse(
                items=[HostWorkspaceView(workspace_id="ws-elsewhere", max_environments=1)]
            )
        return raw, value

    monkeypatch.setattr(prompt, "read_answer", stale)

    with serve_local_api(served) as (_, url):
        local = bind_local_only(allow_base_urls=(url,))
        refused = local.runner.invoke(blizzard, ["runner", "prompt", "clear", "--runner-url", url])

    assert refused.exit_code == 1, refused.output
    assert isinstance(refused.exception, SystemExit)
    # The served app shares this process, so its own JSON log lines land in the captured output too.
    said = [line for line in refused.output.splitlines() if not line.startswith("{") and "is deprecated" not in line]
    assert len(said) == 1, refused.output
    assert "did not clear the prompt of workspace ws-elsewhere" in said[0]
    assert "urn:blizzard:problem:workspace-unknown" in said[0]


def _serve(*args: str) -> Result:
    return bind_local_only().runner.invoke(services, ["runner", *args])


def test_winter_fleet_installs_into_a_stopped_hosts_store(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    _set_prompt(root)
    workspace_id = load_runner_config(root).home_workspace.id
    sample = PACKAGED.names[0]

    installed = _serve("prompt", "install", sample, "--dir", str(root))

    assert installed.exit_code == 0, installed.output
    assert "stopped host's store" in installed.output
    shown = _run("workspace", "get", workspace_id, "--dir", str(root))
    assert json.loads(shown.stdout)["settings"]["prompt_file"] == str(root / WORKSPACE_PROMPT_FILENAME)


def test_winter_fleet_refuses_an_install_on_a_running_host_and_writes_nothing(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    _set_prompt(root)
    workspace_id = load_runner_config(root).home_workspace.id
    before = json.loads(_run("workspace", "get", workspace_id, "--dir", str(root)).stdout)

    with serve_local_api(root):
        installed = _serve("prompt", "install", PACKAGED.names[0], "--dir", str(root))
        after = json.loads(_run("workspace", "get", workspace_id, "--dir", str(root)).stdout)

    assert installed.exit_code == 1, installed.output
    assert "use `winter runner prompt install` while it runs" in installed.output
    assert not (root / WORKSPACE_PROMPT_FILENAME).exists()
    assert after == before


def test_a_failed_live_install_never_falls_through_to_the_stopped_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = init_runner_home(tmp_path)
    _set_prompt(root)
    workspace_id = load_runner_config(root).home_workspace.id
    before = json.loads(_run("workspace", "get", workspace_id, "--dir", str(root)).stdout)

    # It answered its probe, then went away before the listing.
    def answered(*_args: object) -> bool:
        return True

    monkeypatch.setattr(prompt, "host_answers", answered)

    installed = _run("prompt", "install", PACKAGED.names[0], "--dir", str(root))

    assert installed.exit_code == 1, installed.output
    assert "stopped host's store" not in installed.output
    assert not (root / WORKSPACE_PROMPT_FILENAME).exists()
    assert json.loads(_run("workspace", "get", workspace_id, "--dir", str(root)).stdout) == before


def test_winter_fleet_refuses_a_stopped_host_write_while_its_lock_is_held(tmp_path: Path) -> None:
    from winter_fleet.runner.host_layout import HostLayout, HostLock

    root = init_runner_home(tmp_path)
    _set_prompt(root)
    workspace_id = load_runner_config(root).home_workspace.id
    before = json.loads(_run("workspace", "get", workspace_id, "--dir", str(root)).stdout)

    with HostLock.acquire(HostLayout(root)):
        cleared = _serve("prompt", "clear", "--dir", str(root))

    assert cleared.exit_code != 0, cleared.output
    assert "stop it first" in cleared.output
    assert json.loads(_run("workspace", "get", workspace_id, "--dir", str(root)).stdout) == before
