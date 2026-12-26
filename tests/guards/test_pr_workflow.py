from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.support.repo_files import repo_root

_WORKFLOW = yaml.safe_load((repo_root() / ".github" / "workflows" / "pr.yml").read_text())
_HOTFIX_LANE = (
    "${{ github.base_ref == 'master' && startsWith(github.head_ref, 'hotfix/')"
    " && github.event.pull_request.head.repo.full_name == github.repository }}"
)


def test_pull_requests_into_master_and_release_lines_run() -> None:
    assert _WORKFLOW[True] == {"pull_request": {"branches": ["master", "release/**"]}}


def test_the_pull_request_runs_the_whole_suite_with_the_full_crash_sweep() -> None:
    job = _WORKFLOW["jobs"]["upper-tiers"]
    assert job["uses"] == "./.github/workflows/upper-tiers.yml"
    assert job["with"] == {"full_suite": True, "crash_sweep_ci": "", "lint_only": _HOTFIX_LANE}


def test_only_a_same_repo_hotfix_pull_request_into_master_runs_the_gate_and_tiers_lint_only() -> None:
    for name in ("gate", "upper-tiers"):
        assert _WORKFLOW["jobs"][name]["with"]["lint_only"] == _HOTFIX_LANE


def test_the_conditional_proofs_never_take_the_hotfix_lane() -> None:
    proofs = ("store-baseline", "migrations-changed", "migration-backends", "store-baseline-result")
    for name in (*proofs, "cut-wheel", "rehearsal", "rehearsal-result"):
        assert "lint_only" not in str(_WORKFLOW["jobs"][name])


def test_the_gate_and_upper_tiers_run_for_every_base() -> None:
    for name in ("gate", "upper-tiers"):
        assert "if" not in _WORKFLOW["jobs"][name]


def test_line_provenance_runs_only_on_a_release_base() -> None:
    job = _WORKFLOW["jobs"]["line-provenance"]
    assert job["if"] == "${{ startsWith(github.base_ref, 'release/') }}"


def test_line_provenance_checks_the_full_history_between_base_and_head() -> None:
    job = _WORKFLOW["jobs"]["line-provenance"]
    checkout = next(s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == 0
    run = next(s for s in job["steps"] if "run" in s)
    assert run["run"] == './scripts/check-line-provenance.sh "$BASE_SHA" "$HEAD_SHA"'
    assert run["env"] == {
        "BASE_SHA": "${{ github.event.pull_request.base.sha }}",
        "HEAD_SHA": "${{ github.event.pull_request.head.sha }}",
    }


def test_the_store_baseline_runs_only_when_a_pull_request_changes_a_store_revision() -> None:
    """The path check is a job, never a workflow-level ``paths:`` filter that would gate every other job."""
    assert "paths" not in _WORKFLOW[True]["pull_request"]
    jobs = _WORKFLOW["jobs"]
    job = jobs["store-baseline"]
    assert job["uses"] == "./.github/workflows/store-baseline.yml"
    assert job["needs"] == ["versions-changed"]
    assert job["if"] == "${{ needs.versions-changed.outputs.changed == 'true' }}"
    assert job["permissions"] == {"contents": "read"}
    for gated in ("gate", "upper-tiers"):
        assert "needs" not in jobs[gated]


def test_the_revision_check_diffs_both_versions_directories_between_base_and_head() -> None:
    job = _WORKFLOW["jobs"]["versions-changed"]
    checkout = next(s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == 0
    diff = next(s for s in job["steps"] if s.get("id") == "diff")
    assert diff["env"] == {
        "BASE_SHA": "${{ github.event.pull_request.base.sha }}",
        "HEAD_SHA": "${{ github.event.pull_request.head.sha }}",
    }
    assert 'git diff --quiet "$BASE_SHA...$HEAD_SHA"' in diff["run"]
    assert "src/winter_fleet/hub/store/migrations/versions" in diff["run"]
    assert "src/winter_fleet/runner/store/migrations/versions" in diff["run"]
    assert job["outputs"] == {"changed": "${{ steps.diff.outputs.changed }}"}


def test_the_migration_check_runs_the_paths_script_between_base_and_head() -> None:
    job = _WORKFLOW["jobs"]["migrations-changed"]
    checkout = next(s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == 0
    diff = next(s for s in job["steps"] if s.get("id") == "diff")
    assert diff["env"] == {
        "BASE_SHA": "${{ github.event.pull_request.base.sha }}",
        "HEAD_SHA": "${{ github.event.pull_request.head.sha }}",
    }
    # A command substitution inside `echo` would swallow the script's failure.
    assert diff["run"].splitlines() == [
        'changed="$(./scripts/migration-paths-changed.sh "$BASE_SHA" "$HEAD_SHA")"',
        'echo "changed=$changed" >> "$GITHUB_OUTPUT"',
    ]
    assert job["outputs"] == {"changed": "${{ steps.diff.outputs.changed }}"}


def test_the_migration_tests_run_only_on_a_relevant_path() -> None:
    job = _WORKFLOW["jobs"]["migration-backends"]
    assert job["uses"] == "./.github/workflows/migration-backends.yml"
    assert job["needs"] == ["migrations-changed"]
    assert job["if"] == "${{ needs.migrations-changed.outputs.changed == 'true' }}"
    assert job["permissions"] == {"contents": "read"}


def test_both_store_proofs_are_required_through_one_always_running_result_job() -> None:
    job = _WORKFLOW["jobs"]["store-baseline-result"]
    assert job["name"] == "store baseline (blizzard:store-baseline)"
    assert job["needs"] == ["versions-changed", "store-baseline", "migrations-changed", "migration-backends"]
    assert job["if"] == "${{ !cancelled() }}"
    checkout, verdict, timing = job["steps"]
    assert job["permissions"] == {"contents": "read", "actions": "read"}
    assert "42m47s" in timing["run"]
    assert "GITHUB_STEP_SUMMARY" in timing["run"]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"] == {"persist-credentials": False}
    assert verdict["env"] == {
        "BASELINE_DETECT": "${{ needs.versions-changed.result }}",
        "BASELINE_CHANGED": "${{ needs.versions-changed.outputs.changed }}",
        "BASELINE_RESULT": "${{ needs.store-baseline.result }}",
        "MIGRATIONS_DETECT": "${{ needs.migrations-changed.result }}",
        "MIGRATIONS_CHANGED": "${{ needs.migrations-changed.outputs.changed }}",
        "MIGRATIONS_RESULT": "${{ needs.migration-backends.result }}",
    }
    run = verdict["run"]
    assert run.startswith("./scripts/conditional-proof-result.sh")
    assert '"$BASELINE_DETECT" "$BASELINE_CHANGED" "$BASELINE_RESULT"' in run
    assert '"$MIGRATIONS_DETECT" "$MIGRATIONS_CHANGED" "$MIGRATIONS_RESULT"' in run


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq is not installed")
@pytest.mark.parametrize("present", [False, True])
def test_a_successful_proof_requires_a_measured_job_record(tmp_path: Path, present: bool) -> None:
    step = _WORKFLOW["jobs"]["store-baseline-result"]["steps"][-1]
    summary = tmp_path / "summary"
    record = (
        '{"name":"migration-backends / proof (blizzard:postgres-migration-fixtures)",'
        '"started_at":"2026-01-01T00:00:00Z","completed_at":"2026-01-01T00:21:04Z"}'
    )
    result = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", 'gh() { echo "$JOBS"; }\n' + step["run"]],
        env=dict(
            os.environ,
            JOBS='{"jobs":[' + (record if present else "") + "]}",
            GITHUB_STEP_SUMMARY=str(summary),
            MISE_TRUSTED_CONFIG_PATHS="/",
        ),
        check=False,
    )
    if present:
        assert result.returncode == 0
        assert "Candidate: 21m04s" in summary.read_text()
    else:
        assert result.returncode != 0
        assert not summary.exists()
    assert not step.get("continue-on-error")
    assert step["if"] == "${{ !cancelled() && needs.migration-backends.result == 'success' }}"


def test_a_release_cut_is_detected_by_the_trailer_helper_the_line_provenance_check_shares() -> None:
    job = _WORKFLOW["jobs"]["release-cut"]
    checkout = next(s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == 0
    detect = next(s for s in job["steps"] if s.get("id") == "detect")
    assert './scripts/release-cut-in-range.sh "$BASE_SHA" "$HEAD_SHA"' in detect["run"]
    assert job["outputs"] == {"cut": "${{ steps.detect.outputs.cut }}"}
    for script in ("check-line-provenance.sh", "release-cut-in-range.sh"):
        assert 'source "$(dirname "$0")/trailers.sh"' in (repo_root() / "scripts" / script).read_text()


def test_the_rehearsal_runs_only_on_a_cut_against_a_wheel_built_from_the_head() -> None:
    jobs = _WORKFLOW["jobs"]
    assert jobs["cut-wheel"]["needs"] == ["release-cut"]
    assert jobs["cut-wheel"]["if"] == "${{ needs.release-cut.outputs.cut == 'true' }}"
    checkout = next(s for s in jobs["cut-wheel"]["steps"] if str(s.get("uses", "")).startswith("actions/checkout@"))
    assert checkout["with"]["ref"] == "${{ github.event.pull_request.head.sha }}"
    build = next(s for s in jobs["cut-wheel"]["steps"] if "build the wheel" in s.get("name", ""))
    assert "BLIZZARD_VERSION=" in build["run"]
    assert "tomllib.load(open('pyproject.toml', 'rb'))['project']['version']" in build["run"]
    assert "./scripts/build-wheel.sh" in build["run"]
    upload = next(
        s for s in jobs["cut-wheel"]["steps"] if str(s.get("uses", "")).startswith("actions/upload-artifact@")
    )
    assert upload["with"]["name"] == "release-cut-wheel"
    rehearsal = jobs["rehearsal"]
    assert rehearsal["uses"] == "./.github/workflows/rehearsal.yml"
    assert rehearsal["needs"] == ["cut-wheel"]
    assert rehearsal["with"] == {"candidate_artifact": "release-cut-wheel"}


def test_the_release_cut_rehearsal_is_required_through_an_always_running_result_job() -> None:
    job = _WORKFLOW["jobs"]["rehearsal-result"]
    assert job["name"] == "upgrade rehearsal (release cut)"
    assert job["needs"] == ["release-cut", "cut-wheel", "rehearsal"]
    assert job["if"] == "${{ !cancelled() }}"
    run = job["steps"][0]["run"]
    assert '[ "$RESULT" = skipped ] && [ "$CUT" = false ] && exit 0' in run
