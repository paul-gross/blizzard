"""`.github/workflows/release.yml` — how a marked tag publishes the native Fleet clients with the services.

The job conditions are evaluated over candidate, promotion and patch runs, so a failed, skipped or cancelled client leg
is shown to stop the image push and the publication rather than asserted textually alone.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

import pytest

from tests.support.ci_workflows import Job, Step, load_workflow
from tests.support.repo_files import repo_root

_WORKFLOW = repo_root() / ".github/workflows/release.yml"
_TARGETS = ("x86_64-unknown-linux-musl", "aarch64-unknown-linux-musl", "aarch64-apple-darwin", "x86_64-apple-darwin")
_MATRIX = [
    {"target": "x86_64-unknown-linux-musl", "runner": "ubuntu-24.04"},
    {"target": "aarch64-unknown-linux-musl", "runner": "ubuntu-24.04-arm"},
    {"target": "aarch64-apple-darwin", "runner": "macos-15"},
    {"target": "x86_64-apple-darwin", "runner": "macos-15-intel"},
]
_GUARD = "python3 scripts/release_publication.py"


def _jobs() -> dict[str, Job]:
    return load_workflow(_WORKFLOW)["jobs"]


def _steps(job: str) -> list[Step]:
    return _jobs()[job]["steps"]


def _index(job: str, predicate: Callable[[Step], bool]) -> int:
    matches = [i for i, step in enumerate(_steps(job)) if predicate(step)]
    assert len(matches) == 1, [s.get("name") or s.get("uses") for s in _steps(job)]
    return matches[0]


def _runs(fragment: str) -> Callable[[Step], bool]:
    return lambda step: fragment in str(step.get("run", ""))


def _push(step: Step) -> bool:
    return str(step.get("uses", "")).startswith("docker/build-push-action@")


# --- the job graph, evaluated ---------------------------------------------------------------------------------------


def _needs(job: Job) -> list[str]:
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else list(needs)


def _contains(text: str, part: str) -> bool:
    return part in text


def _ends_with(text: str, suffix: str) -> bool:
    return text.endswith(suffix)


def _evaluate(
    condition: str, results: Mapping[str, str], outputs: Mapping[str, str], ref: str, ancestors: set[str]
) -> bool:
    """GitHub's job `if` over the subset release.yml uses; a condition without a status function implies success()."""
    expression = condition.strip()
    if expression.startswith("${{"):
        expression = expression[3:-2].strip()
    if not re.search(r"\b(cancelled|failure|success|always)\(\)", expression):
        expression = f"success() && ({expression})"
    python = re.sub(r"needs\.([\w-]+)\.result", lambda m: f"results[{m[1]!r}]", expression)
    python = re.sub(r"needs\.proof\.outputs\.(\w+)", lambda m: f"outputs[{m[1]!r}]", python)
    python = python.replace("github.ref_name", "ref").replace("&&", " and ").replace("||", " or ")
    python = re.sub(r"!(?!=)", " not ", python)
    namespace: dict[str, object] = {
        "results": results,
        "outputs": outputs,
        "ref": ref,
        "cancelled": lambda: any(result == "cancelled" for result in results.values()),
        "failure": lambda: any(results[name] == "failure" for name in ancestors),
        "success": lambda: all(results[name] == "success" for name in ancestors),
        "contains": _contains,
        "endsWith": _ends_with,
    }
    return bool(eval(python, namespace))


def _simulate(ref: str, borrowed: bool, outcomes: Mapping[str, str] | None = None) -> dict[str, str]:
    """Each job's result for a tag run where every job that runs ends as `outcomes` says, success by default."""
    jobs = _jobs()
    results: dict[str, str] = {}
    outputs = {"borrowed": "true" if borrowed else "", "candidate_tag": "", "notes_sha256": ""}
    pending = list(jobs)
    while pending:
        name = next(n for n in pending if all(need in results for need in _needs(jobs[n])))
        pending.remove(name)
        direct = _needs(jobs[name])
        condition = jobs[name].get("if", "success()")
        runs = _evaluate(str(condition), results, outputs, ref, set(direct))
        results[name] = (outcomes or {}).get(name, "success") if runs else "skipped"
    return results


_PUBLISHING = ("build", "publish", "verify", "client-install")


@pytest.mark.parametrize(
    ("ref", "borrowed", "skipped"),
    [
        ("v0.7.0-rc.1", False, set[str]()),
        ("v0.7.0", True, {"gate", "upper-tiers", "isolation-cross-check", "rehearsal", "store-baseline"}),
        ("v0.7.1-rc.1", False, set[str]()),
        ("v0.7.1", True, {"gate", "upper-tiers", "isolation-cross-check", "rehearsal"}),
    ],
    ids=("candidate", "promotion", "patch-candidate", "patch"),
)
def test_every_tag_builds_its_clients_and_publishes_them_last(ref: str, borrowed: bool, skipped: set[str]) -> None:
    results = _simulate(ref, borrowed)
    assert {name for name, result in results.items() if result == "skipped"} == skipped
    assert results["clients"] == "success"
    assert all(results[name] == "success" for name in _PUBLISHING)


@pytest.mark.parametrize("ref", ["v0.7.0-rc.1", "v0.7.0", "v0.7.1"])
@pytest.mark.parametrize("outcome", ["failure", "skipped", "cancelled"])
@pytest.mark.parametrize("leg", ["clients", "wheel"])
def test_a_client_leg_that_did_not_succeed_stops_the_push_and_the_publication(ref: str, outcome: str, leg: str) -> None:
    results = _simulate(ref, borrowed="-rc." not in ref, outcomes={leg: outcome})
    assert all(results[name] == "skipped" for name in _PUBLISHING)


def test_a_failed_verifier_never_installs_and_a_failed_install_is_last() -> None:
    assert _simulate("v0.7.0-rc.1", False, {"verify": "failure"})["client-install"] == "skipped"
    assert not [name for name, job in _jobs().items() if "client-install" in _needs(job)]


# --- the clients and the version ------------------------------------------------------------------------------------


def test_the_clients_are_called_with_the_validated_version_and_read_only() -> None:
    clients = _jobs()["clients"]
    assert clients["uses"] == "./.github/workflows/client-packages.yml"
    assert clients["needs"] == ["wheel"]
    assert clients["with"] == {"version": "${{ needs.wheel.outputs.version }}"}
    assert clients["permissions"] == {"contents": "read"}
    assert "if" not in clients and "secrets" not in clients


# --- build: collect before the push, transfer after it --------------------------------------------------------------


def test_build_collects_this_runs_bundles_outside_the_image_context_before_the_push() -> None:
    download = _index("build", lambda s: "fleet-clients-" in str(s.get("with", {}).get("pattern", "")))
    step = _steps("build")[download]
    assert step["with"] == {
        "pattern": "fleet-clients-${{ github.run_id }}-*",
        "path": "${{ runner.temp }}/incoming",
        "merge-multiple": False,
    }
    collect = _index("build", _runs("scripts/fleet_release.py collect"))
    assert '"$GITHUB_RUN_ID" "$VERSION" "$GITHUB_SHA" "$RUNNER_TEMP/incoming" "$RUNNER_TEMP/checked"' in str(
        _steps("build")[collect]["run"]
    )
    assert download < collect < _index("build", _push)


def test_build_checks_the_root_pins_before_the_push() -> None:
    pins = _index("build", _runs("fleet_release.py launcher-pins fleet-cli-release.toml"))
    assert _steps("build")[pins]["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert pins < _index("build", _push)


def test_build_refuses_a_pushed_version_or_an_existing_release_immediately_before_the_push() -> None:
    push = _index("build", _push)
    guard = _steps("build")[push - 1]
    assert guard["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert guard["run"].splitlines() == [
        f'{_GUARD} unpushed "${{GITHUB_RUN_ID}}" "${{GITHUB_RUN_ATTEMPT}}"',
        f'{_GUARD} unpublished "${{GITHUB_REF_NAME}}"',
    ]


def test_the_pushing_attempt_reaches_every_job_after_the_push() -> None:
    assert _jobs()["build"]["outputs"]["pushed_attempt"] == "${{ github.run_attempt }}"
    assert _jobs()["publish"]["outputs"]["pushed_attempt"] == "${{ needs.build.outputs.pushed_attempt }}"
    assert _jobs()["verify"]["outputs"] == {"pushed_attempt": "${{ needs.publish.outputs.pushed_attempt }}"}
    sources = {"publish": "build", "verify": "publish", "client-install": "verify"}
    for job, source in sources.items():
        [guard] = [s for s in _steps(job) if f"{_GUARD} pushing-attempt {job}" in str(s.get("run", ""))]
        assert f'pushing-attempt {job} "${{PUSHED_ATTEMPT}}"' in guard["run"]
        assert guard["env"]["PUSHED_ATTEMPT"] == f"${{{{ needs.{source}.outputs.pushed_attempt }}}}"


def test_the_checked_client_files_reach_the_inventory_after_the_push_and_before_the_sums_and_attestation() -> None:
    transfer = _index("build", _runs(f'{_GUARD} transfer "$RUNNER_TEMP/checked" inventory'))
    sums = _index("build", _runs("release-inventory.sh"))
    check = _index("build", _runs(f'{_GUARD} inventory "$VERSION" inventory'))
    attest = _index("build", lambda s: s.get("with", {}).get("subject-path") == "inventory/*")
    assert _index("build", _push) < transfer < sums < check < attest


# --- notes ----------------------------------------------------------------------------------------------------------


def test_a_promotion_replaces_the_rendered_notes_through_the_selector_before_the_push() -> None:
    render = _index("build", _runs('render "${GITHUB_REF_NAME}" --breaks compat-breaks.json > release-notes.md'))
    select = _index("build", _runs("--promote-from"))
    step = _steps("build")[select]
    assert step["if"] == "${{ needs.proof.outputs.candidate_tag != '' }}"
    assert step["env"] == {
        "GH_TOKEN": "${{ github.token }}",
        "CANDIDATE_TAG": "${{ needs.proof.outputs.candidate_tag }}",
        "NOTES_SHA256": "${{ needs.proof.outputs.notes_sha256 }}",
    }
    run = str(step["run"])
    assert (
        'gh api "repos/${GITHUB_REPOSITORY}/releases/tags/${CANDIDATE_TAG}" > "$RUNNER_TEMP/candidate-release.json"'
        in run
    )
    for argument in (
        "--breaks compat-breaks.json",
        '--promote-from "$CANDIDATE_TAG"',
        '--notes-sha256 "$NOTES_SHA256"',
        '--candidate-release "$RUNNER_TEMP/candidate-release.json"',
    ):
        assert argument in run
    assert run.rstrip().endswith('mv "$RUNNER_TEMP/promoted-notes.md" release-notes.md')
    assert render < select < _index("build", _push)


def test_the_candidate_digest_reaches_the_public_body_check() -> None:
    assert _jobs()["build"]["outputs"]["notes_sha256"] == "${{ needs.proof.outputs.notes_sha256 }}"
    assert _jobs()["publish"]["outputs"]["notes_sha256"] == "${{ needs.build.outputs.notes_sha256 }}"
    verify = _steps("verify")[_index("verify", _runs("./verify-release.sh"))]
    assert verify["env"] == {"RELEASE_NOTES_SHA256": "${{ needs.publish.outputs.notes_sha256 }}"}


# --- publish --------------------------------------------------------------------------------------------------------


def test_publish_refuses_a_rerun_and_any_release_or_draft_before_its_one_create_call() -> None:
    guard = _index("publish", _runs(f"{_GUARD} pushing-attempt publish"))
    step = _steps("publish")[guard]
    assert step["env"]["GH_TOKEN"] == "${{ secrets.GITHUB_TOKEN }}"
    assert f'{_GUARD} unpublished "${{GITHUB_REF_NAME}}"' in step["run"]
    create = _index("publish", _runs("gh release create"))
    assert guard < create
    assert (
        sum(str(s.get("run", "")).count("gh release create") for j in _jobs().values() for s in j.get("steps", [])) == 1
    )


@pytest.mark.parametrize("job", ["build", "publish"])
def test_a_failure_after_the_push_reports_the_digest_and_every_moved_tag(job: str) -> None:
    [report] = [s for s in _steps(job) if "release-image-spent.sh" in str(s.get("run", ""))]
    assert report["run"] == './scripts/release-image-spent.sh "$IMAGE_DIGEST" "$IMAGE_TAGS"'
    assert report == _steps(job)[-1]
    if job == "build":
        assert report["if"] == "${{ failure() && steps.build_push.outputs.digest != '' }}"
        assert report["env"]["IMAGE_DIGEST"] == "${{ steps.build_push.outputs.digest }}"
    else:
        assert report["if"] == "${{ failure() }}"
        assert report["env"] == {
            "IMAGE_DIGEST": "${{ needs.build.outputs.image_digest }}",
            "IMAGE_TAGS": "${{ needs.build.outputs.image_tags }}",
        }
        assert _jobs()["build"]["outputs"]["image_digest"] == "${{ steps.build_push.outputs.digest }}"


# --- verify and client-install --------------------------------------------------------------------------------------


def test_verify_refuses_a_rerun_before_it_verifies() -> None:
    assert _index("verify", _runs(f"{_GUARD} pushing-attempt verify")) < _index("verify", _runs("./verify-release.sh"))


def test_client_install_runs_four_native_jobs_after_the_verifier_holding_read_only() -> None:
    job: dict[str, Any] = dict(_jobs()["client-install"])
    assert job["name"] == "client-install (${{ matrix.target }})"
    assert job["needs"] == ["verify"]
    assert job["if"] == "${{ !cancelled() && needs.verify.result == 'success' }}"
    assert job["permissions"] == {"contents": "read"}
    assert job["timeout-minutes"] == 20
    assert job["strategy"] == {"fail-fast": False, "matrix": {"include": _MATRIX}}
    assert {entry["target"] for entry in _MATRIX} == set(_TARGETS)
    assert "continue-on-error" not in job and not any("continue-on-error" in s for s in job["steps"])


def test_client_install_installs_this_runs_bundle_from_the_published_release_after_refusing_a_rerun() -> None:
    steps = _steps("client-install")
    assert steps[0]["with"] == {"persist-credentials": False}
    guard = _index("client-install", _runs(f"{_GUARD} pushing-attempt client-install"))
    derive = _index("client-install", _runs("FLEET_VERSION=${GITHUB_REF_NAME#v}"))
    download = _index("client-install", lambda s: str(s.get("uses", "")).startswith("actions/download-artifact@"))
    install = _index("client-install", _runs("scripts/fleet_release.py install"))
    assert guard < derive < download < install
    assert "FLEET_COMMIT=$(git rev-parse HEAD)" in steps[derive]["run"]
    assert steps[download]["with"] == {
        "name": "fleet-clients-${{ github.run_id }}-${{ env.FLEET_COMMIT }}-${{ env.FLEET_VERSION }}-${{ matrix.target }}",
        "path": "${{ runner.temp }}/out",
    }
    assert '"$REPOSITORY" "$FLEET_VERSION" "$TARGET" "$RUNNER_TEMP/out" fleet-cli-release.toml' in steps[install]["run"]
    assert all("GH_TOKEN" not in str(step.get("env", {})) for step in steps)


@pytest.mark.parametrize("job", ["publish", "verify", "client-install"])
def test_every_protected_boundary_refuses_an_attempt_that_did_not_push(job: str) -> None:
    assert any(f"{_GUARD} pushing-attempt {job}" in str(step.get("run", "")) for step in _steps(job))


def test_the_proof_requires_exactly_the_install_jobs_this_workflow_names() -> None:
    proof = (repo_root() / "scripts/borrowed_proof.py").read_text()
    assert 'f"client-install ({q})"' in proof
    assert _jobs()["verify"]["name"] in proof
