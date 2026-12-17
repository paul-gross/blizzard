"""``.github/workflows/isolation-cross-check.yml``'s suite checkouts."""

from __future__ import annotations

import pytest
import yaml

from tests.support.repo_files import repo_root

_JOBS = yaml.safe_load((repo_root() / ".github" / "workflows" / "isolation-cross-check.yml").read_text())["jobs"]


@pytest.mark.parametrize("job", ("declared", "raised"))
def test_a_suite_checkout_includes_release_tags(job: str) -> None:
    """The service suite's old-installation fixture installs a supported published release, read from the tags."""
    checkout = next(step for step in _JOBS[job]["steps"] if step.get("name") == "checkout blizzard")
    assert checkout["uses"] == "actions/checkout@v5"
    assert checkout["with"]["fetch-depth"] == 0
    assert checkout["with"].get("fetch-tags", True) is not False


@pytest.mark.parametrize("job", ("declared", "raised"))
def test_fleet_setup_resolves_its_launcher_from_the_event_alone(job: str) -> None:
    text = str(_JOBS[job])
    assert "fleet-cli-setup" in text
    assert "WINTER_SOURCE" not in text and "BLIZZARD_FLEET_STAGED_LAUNCHER" not in text
