"""``closing_after`` treats every successful end alike and reports a failing finalizer once."""

from collections.abc import Callable

import click
import pytest
from click.testing import CliRunner

from blizzard.cli.command_root import closing_after


def _command(block: Callable[[], None], handed: list[BaseException | None]) -> click.Command:
    def close(failure: BaseException | None) -> None:
        handed.append(failure)
        raise ExceptionGroup("close", [RuntimeError("boom")])

    @click.command()
    def run() -> None:
        with closing_after(close):
            block()

    return run


def _return() -> None:
    return None


def _exit_zero() -> None:
    raise click.exceptions.Exit(0)


@pytest.mark.parametrize("block", [_return, _exit_zero])
def test_a_successful_end_hands_none_and_a_finalizer_failure_exits_nonzero(block: Callable[[], None]) -> None:
    handed: list[BaseException | None] = []

    result = CliRunner().invoke(_command(block, handed), [])

    assert handed == [None]
    assert result.exit_code == 1
    assert "cleanup failed: RuntimeError: boom" in result.output
    assert "Traceback" not in result.output


def test_a_block_failure_warns_of_the_finalizer_and_still_raises() -> None:
    handed: list[BaseException | None] = []

    def fail() -> None:
        raise ValueError("block")

    result = CliRunner().invoke(_command(fail, handed), [])

    assert isinstance(handed[0], ValueError)
    assert isinstance(result.exception, ValueError)
    assert "warning: cleanup failed: RuntimeError: boom" in result.output
