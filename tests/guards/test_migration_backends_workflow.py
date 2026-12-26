"""``.github/workflows/migration-backends.yml`` — the two-backend migration proof: called by a pull request, scheduled,
or dispatched, read-only, the rehearsal's Postgres service, and the proof script run one pass to a step."""

from __future__ import annotations

from tests.support.ci_workflows import load_workflow
from tests.support.repo_files import repo_root

_WORKFLOWS = repo_root() / ".github" / "workflows"
_WORKFLOW = load_workflow(_WORKFLOWS / "migration-backends.yml")
_JOB = _WORKFLOW["jobs"]["migration-backends"]
_CENSUS, _BACKENDS = (s for s in _JOB["steps"] if "postgres-migration-fixtures.sh" in str(s.get("run", "")))


def test_it_is_callable_runs_daily_and_on_demand() -> None:
    triggers = _WORKFLOW["on"]
    assert set(triggers) == {"workflow_call", "schedule", "workflow_dispatch"}
    [schedule] = triggers["schedule"]
    assert schedule["cron"].split()[2:] == ["*", "*", "*"]


def test_it_reads_only_and_runs_unconditionally() -> None:
    assert _WORKFLOW["permissions"] == {"contents": "read"}
    assert list(_WORKFLOW["jobs"]) == ["migration-backends"]
    assert "if" not in _JOB


def test_it_runs_against_the_postgres_service_the_rehearsal_uses() -> None:
    rehearsal = load_workflow(_WORKFLOWS / "rehearsal.yml")
    assert _JOB["services"] == rehearsal["jobs"]["leg"]["services"]
    assert _JOB["env"] == {"BLIZZARD_TEST_POSTGRES_URL": "postgresql://postgres:postgres@localhost:5432/postgres"}
    assert any(s.get("run") == "uv sync --extra postgres" for s in _JOB["steps"])


def test_the_census_pass_publishes_its_tally_and_keeps_its_exit_status() -> None:
    # ``shell: bash`` is what turns ``pipefail`` on, so ``tee`` cannot swallow a failed census.
    assert _CENSUS.get("shell") == "bash"
    run = _CENSUS["run"]
    assert 'scripts/postgres-migration-fixtures.sh census | tee "$RUNNER_TEMP/census.log" || status=$?' in run
    assert "grep '^tally: '" in run
    assert '>> "$GITHUB_STEP_SUMMARY"' in run
    assert run.rstrip().endswith('exit "$status"')


def test_the_second_pass_runs_after_a_failed_first_and_records_the_timings() -> None:
    assert _BACKENDS["run"] == "scripts/postgres-migration-fixtures.sh backends"
    assert _BACKENDS["if"] == "${{ !cancelled() }}"
    assert _BACKENDS["env"] == {"BLIZZARD_TEST_TIMINGS": "timings-postgres-migration-fixtures-2.json"}
    assert _CENSUS["env"] == {"BLIZZARD_TEST_TIMINGS": "timings-postgres-migration-fixtures-1.json"}


def test_the_timing_evidence_is_uploaded_on_success_only() -> None:
    upload = next(s for s in _JOB["steps"] if str(s.get("uses", "")).startswith("actions/upload-artifact@"))
    assert upload["if"] == "${{ success() }}"
    path = upload["with"]["path"]
    assert isinstance(path, str)
    assert path.splitlines() == [step["env"]["BLIZZARD_TEST_TIMINGS"] for step in (_CENSUS, _BACKENDS)]
