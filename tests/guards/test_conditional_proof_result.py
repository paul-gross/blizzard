"""``scripts/conditional-proof-result.sh`` — the verdict of the required check that answers for the conditional store
proofs: the relevant, unrelated and failing paths of each."""

from __future__ import annotations

import subprocess

import pytest

from tests.support.repo_files import repo_root

_SCRIPT = repo_root() / "scripts" / "conditional-proof-result.sh"

_RAN = ("success", "true", "success")
_UNRELATED = ("success", "false", "skipped")


def _verdict(*proofs: tuple[str, str, str]) -> subprocess.CompletedProcess[str]:
    args = [arg for index, proof in enumerate(proofs) for arg in (f"proof-{index}", *proof)]
    return subprocess.run([str(_SCRIPT), *args], capture_output=True, text=True, check=False)


@pytest.mark.parametrize("first", [_RAN, _UNRELATED])
@pytest.mark.parametrize("second", [_RAN, _UNRELATED])
def test_each_proof_passes_by_succeeding_or_by_having_nothing_to_cover(
    first: tuple[str, str, str], second: tuple[str, str, str]
) -> None:
    assert _verdict(first, second).returncode == 0


@pytest.mark.parametrize(
    "failed",
    [
        ("success", "true", "failure"),
        ("success", "true", "cancelled"),
        ("success", "true", "skipped"),
        ("failure", "", "skipped"),
        ("skipped", "false", "skipped"),
        ("success", "", "skipped"),
    ],
)
def test_one_proof_that_does_not_hold_fails_the_check_beside_one_that_does(failed: tuple[str, str, str]) -> None:
    for proofs, name in (((failed, _RAN), "proof-0"), ((_RAN, failed), "proof-1")):
        result = _verdict(*proofs)
        assert result.returncode == 1
        assert f"::error::{name}" in result.stdout


@pytest.mark.parametrize("args", [(), ("proof", "success", "false")])
def test_a_short_argument_list_is_refused(args: tuple[str, ...]) -> None:
    assert subprocess.run([str(_SCRIPT), *args], capture_output=True, check=False).returncode == 2
