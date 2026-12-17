"""``.github/workflows/upper-tiers.yml``'s job roster and the stable names the required checks match."""

from __future__ import annotations

import pytest
import yaml

from tests.support.repo_files import repo_root

_WORKFLOW = yaml.safe_load((repo_root() / ".github" / "workflows" / "upper-tiers.yml").read_text())
_JOBS = _WORKFLOW["jobs"]
_SUITE_JOBS = ("ui", "journey", "shell-sweep", "image-smoke", "compose-smoke")


def test_the_full_suite_input_defaults_off_and_the_crash_sweep_defaults_bounded() -> None:
    inputs = _WORKFLOW[True]["workflow_call"]["inputs"]
    assert inputs["full_suite"]["default"] is False
    assert inputs["crash_sweep_ci"]["default"] == "1"


def test_the_lint_only_input_defaults_off() -> None:
    assert _WORKFLOW[True]["workflow_call"]["inputs"]["lint_only"]["default"] is False


@pytest.mark.parametrize("job", ("ui", "journey"))
def test_a_mock_backed_suite_job_runs_only_when_the_full_suite_is_asked_for(job: str) -> None:
    """Behind ``mock-ref``, which ``lint_only`` skips, so the job is skipped with it."""
    assert _JOBS[job]["if"] == "${{ inputs.full_suite }}"
    assert "mock-ref" in _JOBS[job]["needs"]


@pytest.mark.parametrize("job", ("shell-sweep", "image-smoke", "compose-smoke"))
def test_a_smoke_or_the_shell_sweep_runs_only_when_the_full_suite_is_asked_for_and_never_lint_only(job: str) -> None:
    assert _JOBS[job]["if"] == "${{ inputs.full_suite && !inputs.lint_only }}"


def test_lint_only_skips_the_mock_ref_and_the_service_tier_result() -> None:
    assert _JOBS["mock-ref"]["if"] == "${{ !inputs.lint_only }}"
    assert _JOBS["service-tier-result"]["if"] == "${{ !cancelled() && !inputs.lint_only }}"


@pytest.mark.parametrize("job", ("service-tier-result", "crash-sweep", *_SUITE_JOBS))
def test_a_tier_job_name_carries_its_method_id_and_never_its_profile(job: str) -> None:
    name = _JOBS[job]["name"]
    assert name.endswith(")") and ("(blizzard:" in name or "(web:" in name)
    assert "profile" not in name.lower()


def test_the_check_names_the_branch_protection_requires_are_the_ones_the_jobs_emit() -> None:
    assert {_JOBS[job]["name"] for job in ("service-tier-result", "crash-sweep", *_SUITE_JOBS)} == {
        "service tier (blizzard:service-test)",
        "kill-9 crash sweep (blizzard:crash-sweep)",
        "ui (blizzard:ui)",
        "acceptance journey (blizzard:journey)",
        "shell sweep (web:shell-sweep)",
        "hub image smoke (blizzard:image-smoke)",
        "reference compose smoke (blizzard:compose-smoke)",
    }


def test_the_shell_sweep_runs_the_mise_task_after_installing_chromium_from_web() -> None:
    """The browser must match web's own ``playwright`` pin, which the vitest browser runner drives."""
    job = _JOBS["shell-sweep"]
    assert "needs" not in job
    steps = job["steps"]
    install = next(step for step in steps if step.get("run") == "cd web && npx playwright install --with-deps chromium")
    run = next(step for step in steps if step.get("run") == "mise run web-shell-sweep")
    assert steps.index(install) < steps.index(run)
    assert not run.get("continue-on-error", False)
    assert run["timeout-minutes"] <= 30


def test_playwright_uv_bootstrap_has_a_pinned_alternate_source_without_weakening_tests() -> None:
    assert _JOBS["service-playwright"]["env"]["MISE_DISABLE_TOOLS"] == "uv"
    steps = _JOBS["service-playwright"]["steps"]
    primary = next(step for step in steps if step.get("id") == "setup-uv")
    fallback = next(step for step in steps if step.get("name") == "Install uv from PyPI if GitHub setup failed")
    python = next(step for step in steps if step.get("name") == "Python for uv bootstrap")
    mise = next(step for step in steps if step.get("name") == "Node from mise.toml")
    execution = next(
        step for step in steps if step.get("name") == "service tier — the Playwright half, `mise run playwright-shard`"
    )
    assert (
        steps.index(python) < steps.index(primary) < steps.index(fallback) < steps.index(mise) < steps.index(execution)
    )
    assert python["with"]["python-version"] == "3.12"
    assert primary["with"]["version"] == "0.13.6"
    assert "../blizzard-mock/uv.lock" in primary["with"]["cache-dependency-glob"]
    assert primary["continue-on-error"] is True
    assert fallback["if"] == "steps.setup-uv.outcome == 'failure'"
    assert fallback["run"] == "python -m pip install 'uv==0.13.6'"
    assert not fallback.get("continue-on-error", False)
    assert mise["with"]["install_args"] == "node"
    assert not execution.get("continue-on-error", False)
    assert execution["run"] == (
        "cd blizzard && mise run playwright-shard -- --project='service-*' --project=harness --project=harness-auth"
        " --project=harness-runner --project=harness-actions --workers=1 --shard=${{ matrix.shard }}/${{ matrix.shards }}"
    )


def test_playwright_checkout_includes_release_tags() -> None:
    checkout = next(step for step in _JOBS["service-playwright"]["steps"] if step.get("name") == "checkout blizzard")
    assert checkout["uses"] == "actions/checkout@v5"
    assert checkout["with"]["fetch-depth"] == 0
    assert checkout["with"].get("fetch-tags", True) is not False


_CRASH_SUITE = "crash-sweep-${{ inputs.crash_sweep_ci == '1' && 'bounded' || 'full' }}"
_SHARD = "-${{ matrix.shard }}"


@pytest.mark.parametrize(
    ("job", "artifact", "path"),
    (
        ("service-tier", f"timings-service-pytest{_SHARD}", f"blizzard/timings-service-pytest{_SHARD}.json"),
        ("service-playwright", f"timings-service-playwright{_SHARD}", f"report-service-playwright{_SHARD}.json"),
        ("crash-sweep", f"timings-{_CRASH_SUITE}", f"blizzard/timings-{_CRASH_SUITE}.json"),
        ("ui", "timings-ui", "report-ui.json"),
        ("journey", "timings-journey", "report-journey.json"),
    ),
)
def test_a_tier_keeps_only_its_timing_file_and_only_on_success(job: str, artifact: str, path: str) -> None:
    """The timing upload never carries ``test-results/``, daemon logs, or ``.run/`` — a failure's evidence is the
    separate failure-only upload."""
    steps = _JOBS[job]["steps"]
    [upload] = [s for s in steps if s.get("with", {}).get("name") == artifact]
    assert upload["if"] == "${{ success() }}"
    assert upload["with"]["path"] == path
    assert upload["with"]["retention-days"] <= 14
    if path.startswith("report-"):
        [copy] = [s for s in steps if s.get("run", "").startswith("cp ") and path in s["run"]]
        assert copy["if"] == "${{ success() }}"
        assert copy["run"] == f"cp blizzard/tests/test-results/report.json {path}"
    else:
        [test] = [s for s in steps if "BLIZZARD_TEST_TIMINGS" in s.get("env", {})]
        assert f"blizzard/{test['env']['BLIZZARD_TEST_TIMINGS']}" == path


@pytest.mark.parametrize("job", ("service-playwright",))
def test_fleet_setup_resolves_its_launcher_from_the_event_alone(job: str) -> None:
    text = str(_JOBS[job])
    assert "fleet-cli-setup" in text
    assert "WINTER_SOURCE" not in text and "BLIZZARD_FLEET_STAGED_LAUNCHER" not in text
