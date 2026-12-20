"""The shared CLI command root: one validated ``COMMAND``-lifetime container per invocation, closed as it ends.

Areas register; this module only composes them, builds the container, resolves what the command declares, and closes
it. It names no daemon's type, so any CLI's verbs open their container here."""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import contextmanager

import click

from winter_fleet.foundation.registry.interface import Registry
from winter_fleet.foundation.registry.internal.recording import RecordingRegistry
from winter_fleet.foundation.registry.internal.translation import COMMAND_LIFETIMES, build_container
from winter_fleet.foundation.registry.scopes import ScopeValues

#: One area's registration function.
type Area = Callable[[Registry], None]


def registered(areas: Iterable[Area]) -> RecordingRegistry:
    """What ``areas`` declare, recorded and not yet built."""
    registry = RecordingRegistry()
    for register in areas:
        register(registry)
    return registry


@contextmanager
def command_scope(
    areas: Iterable[Area], *, owner: str, values: ScopeValues, collaborators: Mapping[str, type[object]]
) -> Generator[dict[str, object]]:
    """Build one command's container from ``areas`` over the borrowed ``values``; yield ``collaborators`` by name.

    It closes when the block ends, handing finalizers any failure, resolution's included. A finalizer failing then is
    warned about and the command's own failure still raised. The caller never gets the container or a resolver."""
    container = build_container(registered(areas), COMMAND_LIFETIMES, owner=owner, values=values)
    with closing_after(container.close):
        yield {name: container.resolver.get(wanted) for name, wanted in collaborators.items()}


@contextmanager
def closing_after(close: Callable[[BaseException | None], None]) -> Generator[None]:
    """Run ``close`` when the block ends, handing it the block's failure, or ``None`` after a success.

    A normal return and ``Exit(0)`` are successes. A finalizer failing after a success is one operator-legible error
    and a nonzero exit; after a failure it is warned about, and the block's own failure still raised."""
    try:
        yield
    except click.exceptions.Exit as leaving:
        if leaving.exit_code != 0:
            _close_after_failure(close, leaving)
            raise
        _close_after_success(close)
        raise
    except BaseException as exc:
        _close_after_failure(close, exc)
        raise
    _close_after_success(close)


def _close_after_success(close: Callable[[BaseException | None], None]) -> None:
    try:
        close(None)
    except ExceptionGroup as failures:
        details = "; ".join(f"{type(failure).__name__}: {failure}" for failure in failures.exceptions)
        raise click.ClickException(f"cleanup failed: {details}") from failures


def _close_after_failure(close: Callable[[BaseException | None], None], exc: BaseException) -> None:
    try:
        close(exc)
    except ExceptionGroup as failures:
        for failure in failures.exceptions:
            click.echo(f"warning: cleanup failed: {type(failure).__name__}: {failure}", err=True)
