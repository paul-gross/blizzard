"""Every packaged workspace-prompt sample reaches the native runner client and the lists that name its build inputs."""

from __future__ import annotations

import re

import pytest

from tests.support.repo_files import repo_root
from winter_fleet.runner.harness.workspace_prompts import PACKAGED
from winter_fleet.tools.change_notes.owed import RUNNER_PROMPTS

_ROOT = repo_root()
_SAMPLES = {str(PACKAGED.path(name).relative_to(_ROOT)) for name in PACKAGED.names}
_SAMPLE_PATH = re.compile(r"src/winter_fleet/runner/harness/prompts/samples/[\w-]+/workspace-prompt\.md")


def test_an_edit_to_any_sample_owes_a_change_note() -> None:
    assert _SAMPLES == RUNNER_PROMPTS


@pytest.mark.parametrize(
    "document",
    ["projects/runner-cli/src/settings.rs", ".github/workflows/client-packages.yml", "changes/README.md"],
)
def test_each_list_names_every_sample(document: str) -> None:
    assert set(_SAMPLE_PATH.findall((_ROOT / document).read_text())) == _SAMPLES


def test_the_client_names_each_embedded_sample_after_its_directory() -> None:
    source = (_ROOT / "projects/runner-cli/src/settings.rs").read_text()
    embedded = re.findall(r'"([\w-]+)",\s*include_str!\(\s*"[^"]*/samples/([\w-]+)/workspace-prompt\.md"', source)
    assert embedded == [(name, name) for name in PACKAGED.names]


def test_the_rust_cli_prompt_names_no_other_command_form() -> None:
    prompt = PACKAGED.path("winter-workspace").read_text()
    assert set(re.findall(r"`winter\s+([\w-]+)", prompt)) == {"workspace"}
