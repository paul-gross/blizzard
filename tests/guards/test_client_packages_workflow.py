"""``.github/workflows/client-packages.yml`` — the native Fleet client matrix, its rehearsal triggers and its guards."""

from __future__ import annotations

import re
from typing import Any

import pytest
import yaml

from tests.support.repo_files import repo_root

_WORKFLOWS = repo_root() / ".github" / "workflows"
_PROMPT = "src/winter_fleet/runner/harness/prompts/samples/winter/workspace-prompt.md"
_WORKSPACE_PROMPT = "src/winter_fleet/runner/harness/prompts/samples/winter-workspace/workspace-prompt.md"
_MATRIX = [
    {"target": "x86_64-unknown-linux-musl", "runner": "ubuntu-24.04"},
    {"target": "aarch64-unknown-linux-musl", "runner": "ubuntu-24.04-arm"},
    {"target": "aarch64-apple-darwin", "runner": "macos-15"},
    {"target": "x86_64-apple-darwin", "runner": "macos-15-intel"},
]
_ARTIFACT = "fleet-clients-${{ github.run_id }}-${{ github.sha }}-${{ env.FLEET_VERSION }}-${{ matrix.target }}"


def _workflow() -> dict[Any, Any]:
    return yaml.safe_load((_WORKFLOWS / "client-packages.yml").read_text())


def _jobs() -> dict[str, dict[str, Any]]:
    return _workflow()["jobs"]


def _steps(job: str) -> list[dict[str, Any]]:
    return _jobs()[job]["steps"]


def _step(job: str, name: str) -> dict[str, Any]:
    return next(step for step in _steps(job) if step.get("name") == name)


def _matches(pattern: str, path: str) -> bool:
    """GitHub's path filter: `**` spans directories, `*` stays within one."""
    expression = "".join(
        ".*" if token == "**" else "[^/]*" if token == "*" else re.escape(token)
        for token in re.split(r"(\*\*|\*)", pattern)
    )
    return re.fullmatch(expression, path) is not None


def _triggered(path: str) -> bool:
    return any(_matches(pattern, path) for pattern in _workflow()[True]["pull_request"]["paths"])


def test_a_caller_passes_the_version_and_a_pull_request_rehearses_a_synthetic_candidate() -> None:
    trigger = _workflow()[True]
    assert set(trigger) == {"workflow_call", "pull_request"}
    assert trigger["workflow_call"]["inputs"] == {
        "version": {
            "description": "The validated Fleet version V, the tag without its leading v.",
            "type": "string",
            "required": True,
        }
    }
    assert "secrets" not in trigger["workflow_call"]
    assert _workflow()["env"]["FLEET_VERSION"] == "${{ inputs.version || '0.1.0-rc.1' }}"
    assert _workflow()["env"]["FLEET_COMMIT"] == "${{ github.sha }}"


@pytest.mark.parametrize(
    "path",
    [
        _PROMPT,
        _WORKSPACE_PROMPT,
        ".github/workflows/client-packages.yml",
        ".github/workflows/release.yml",
        "packaging/fleet/about.toml",
        "fleet-cli-release.toml",
        "scripts/fleet_release.py",
        "scripts/fleet_install.py",
        "LICENSE",
        "Cargo.toml",
        "Cargo.lock",
        "rust-toolchain.toml",
        "projects/hub-cli/build.rs",
        "projects/runner-cli/src/main.rs",
        "openapi/hub.json",
    ],
)
def test_each_packaging_input_triggers_the_rehearsal(path: str) -> None:
    assert _triggered(path)


@pytest.mark.parametrize(
    "path",
    [
        "src/winter_fleet/runner/harness/prompts/samples/winter/other.md",
        "src/winter_fleet/hub/app.py",
        "docs/install.md",
        ".github/workflows/pr.yml",
    ],
)
def test_an_unrelated_change_does_not_rehearse(path: str) -> None:
    assert not _triggered(path)


def test_nothing_holds_more_than_read_access() -> None:
    assert _workflow()["permissions"] == {"contents": "read"}
    for job in _jobs().values():
        assert job.get("permissions", {"contents": "read"}) == {"contents": "read"}
    text = (_WORKFLOWS / "client-packages.yml").read_text()
    assert "secrets." not in text
    assert "GH_TOKEN" not in text and "github.token" not in text


def test_no_rehearsal_publishes() -> None:
    text = (_WORKFLOWS / "client-packages.yml").read_text()
    for forbidden in ("gh release", "docker login", "docker push", "attest", "packages: write", "contents: write"):
        assert forbidden not in text


def test_every_checkout_is_the_event_commit_without_credentials() -> None:
    for job in _jobs():
        checkout = _steps(job)[0]
        assert checkout["uses"].startswith("actions/checkout@")
        assert checkout["with"] == {"ref": "${{ github.sha }}", "persist-credentials": False}


def test_every_external_action_is_pinned_to_a_full_commit() -> None:
    for job in _jobs():
        for step in _steps(job):
            if "uses" in step:
                assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", step["uses"]), step["uses"]


def test_the_matrix_is_exactly_the_four_native_targets() -> None:
    package = _jobs()["package"]
    assert package["strategy"] == {"fail-fast": False, "matrix": {"include": _MATRIX}}
    assert package["runs-on"] == "${{ matrix.runner }}"
    assert package["timeout-minutes"] == 60


def test_no_failure_is_ever_swallowed() -> None:
    for name, job in _jobs().items():
        assert "continue-on-error" not in job, name
        for step in job["steps"]:
            assert "continue-on-error" not in step, step
            assert "if" not in step or step["if"] in ("runner.os == 'Linux'", "github.ref_type == 'tag'"), step


def test_a_tag_refuses_a_version_other_than_its_own_before_building() -> None:
    [_, first, *_] = _steps("package")
    assert first["if"] == "github.ref_type == 'tag'"
    assert '"v$FLEET_VERSION" != "$GITHUB_REF_NAME"' in first["run"] and "exit 1" in first["run"]


def test_each_target_builds_packs_smokes_proves_and_preflights_before_staging() -> None:
    order = [step.get("name") for step in _steps("package")]
    stages = ["build", "pack", "smoke", "formula", "preflight", "check the staged bundle", "stage exactly bundle(Q)"]
    assert [name for name in order if name in stages] == stages
    for stage in ("build", "pack", "smoke", "formula", "preflight"):
        assert f"python3 scripts/fleet_release.py {stage} " in _step("package", stage)["run"]
    assert _step("package", "preflight")["env"]["PINS"] == "fleet-cli-release.toml"


def test_staging_uploads_exactly_one_run_scoped_bundle() -> None:
    upload = _step("package", "stage exactly bundle(Q)")
    assert upload["uses"].startswith("actions/upload-artifact@")
    assert upload["with"]["name"] == _ARTIFACT
    assert upload["with"]["if-no-files-found"] == "error"
    assert upload["with"]["overwrite"] == "${{ github.event_name == 'pull_request' }}"
    assert upload["with"]["path"].splitlines() == [
        f"${{{{ runner.temp }}}}/out/{role}-${{{{ matrix.target }}}}.tar.xz{suffix}"
        for role in ("winter-hub", "winter-runner")
        for suffix in ("", ".sha256")
    ]


def test_only_a_pull_request_collects_and_only_after_every_target_succeeded() -> None:
    collect = _jobs()["collect"]
    assert collect["needs"] == ["package"]
    assert collect["if"] == (
        "${{ github.event_name == 'pull_request' && !cancelled() && needs.package.result == 'success' }}"
    )
    download = _step("collect", "download this run's bundles, one directory per artifact")
    assert download["with"]["pattern"] == "fleet-clients-${{ github.run_id }}-*"
    assert download["with"]["merge-multiple"] is False
    run = _step("collect", "collect exactly the four checked bundles")
    assert '"$RUN_ID" "$FLEET_VERSION" "$FLEET_COMMIT"' in run["run"]
    assert run["env"]["RUN_ID"] == "${{ github.run_id }}"
    assert '[ "$count" != 8 ] || [ "$sums" != 8 ]' in _step("collect", "count the checked pairs")["run"]


def test_only_the_tag_workflow_calls_the_matrix() -> None:
    assert "uses: ./.github/workflows/client-packages.yml" in (_WORKFLOWS / "release.yml").read_text()
    for name in ("pr.yml", "push.yml"):
        assert "client-packages" not in (_WORKFLOWS / name).read_text(), name
