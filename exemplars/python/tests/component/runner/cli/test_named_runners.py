"""An offline verb over a real stopped store, its service added by its own area."""

# exemplar: bzh:dependency-injection — the production root resolves the added service and closes what it opened.

from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

from exemplar.runner.cli.offline import named_runners
from tests.support.runner_fakes import FIXTURE_RUNNER_ID
from tests.support.runner_invariant_specimens import healthy


def test_the_added_service_reads_the_stopped_store(tmp_path: Path) -> None:
    healthy(tmp_path / "host")

    result = CliRunner().invoke(named_runners, ["--dir", str(tmp_path / "host")])

    assert result.exit_code == 0, result.output
    assert result.output == f"{FIXTURE_RUNNER_ID}\n"
