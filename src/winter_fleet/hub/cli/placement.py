"""The placement options ``queue move`` and ``backlog move`` share: one form per call, posted as the chunk's
placement in its list, and the success line naming where it landed."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Protocol

import click
from pydantic import TypeAdapter

from winter_fleet.hub.cli.command import FleetCommand
from winter_fleet.hub.cli.context import CliContext

#: In ``--gap``, the edge standing for the front (as LEFT) or the end (as RIGHT).
OPEN_EDGE = "-"

_FORMS = "--front, --after, --before, --between or --gap"

_REMOVED_POSITION = (
    "A numeric POSITION is no longer accepted. Name the place with {forms} instead: POSITION 0 becomes --front, "
    "and any other index N becomes --after the chunk at index N-1 of the list with CHUNK_ID left out."
)


def _refuse_position(ctx: click.Context, param: click.Parameter, value: tuple[str, ...]) -> None:
    """Refuse whatever stands after CHUNK_ID: the legacy absolute index, or any stray positional."""
    if value:
        raise click.UsageError(_REMOVED_POSITION.format(forms=_FORMS), ctx=ctx)


class _RemovedPosition(click.Argument):
    """The retired POSITION slot, kept only to refuse it with its replacement; it renders nowhere."""

    def make_metavar(self, ctx: click.Context) -> str:
        return ""


class _RankedListEntry(Protocol):
    chunk_id: str
    position: int


class _Order(Protocol):
    @property
    def entries(self) -> Sequence[_RankedListEntry]: ...


class MoveCommand(FleetCommand):
    """A ``move`` verb: a negative index, which click reads as an option, is refused with the same replacement."""

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        try:
            return super().parse_args(ctx, args)
        except click.NoSuchOption as exc:
            if exc.option_name.lstrip("-").isdecimal():
                raise click.UsageError(_REMOVED_POSITION.format(forms=_FORMS), ctx=ctx) from exc
            raise


def placement_options[F: Callable[..., Any]](func: F) -> F:
    """The five placement forms, as options of a ``move`` verb, after a slot that refuses the retired POSITION."""
    options = (
        click.option("--front", is_flag=True, help="Place CHUNK_ID at the front."),
        click.option("--after", metavar="CHUNK", help="Place CHUNK_ID right after CHUNK."),
        click.option("--before", metavar="CHUNK", help="Place CHUNK_ID right before CHUNK."),
        click.option(
            "--between",
            nargs=2,
            metavar="AFTER BEFORE",
            help="Place CHUNK_ID somewhere between AFTER and BEFORE, which need not be neighbours. "
            "Refused when BEFORE stands ahead of AFTER.",
        ),
        click.option(
            "--gap",
            nargs=2,
            metavar="LEFT RIGHT",
            help=f"Place CHUNK_ID between the neighbours LEFT and RIGHT, '{OPEN_EDGE}' for the front or the end. "
            "Refused, with nothing moved, when they are no longer neighbours.",
        ),
    )
    func = click.argument(
        "removed_position", nargs=-1, cls=_RemovedPosition, expose_value=False, callback=_refuse_position
    )(func)
    for option in reversed(options):
        func = option(func)
    return func


def placement_of(
    front: bool,
    after: str | None,
    before: str | None,
    between: tuple[str, str] | None,
    gap: tuple[str, str] | None,
) -> dict[str, object]:
    """The placement the one option form names; refused unless exactly one is given."""
    given = [front, after is not None, before is not None, bool(between), bool(gap)]
    if sum(given) != 1:
        raise click.UsageError(f"Name exactly one of {_FORMS}.")
    if front:
        return {"kind": "front"}
    if after is not None:
        return {"kind": "after", "anchor_chunk_id": after}
    if before is not None:
        return {"kind": "before", "anchor_chunk_id": before}
    if between:
        return {"kind": "between", "after_chunk_id": between[0], "before_chunk_id": between[1]}
    assert gap
    left, right = gap
    return {
        "kind": "gap",
        "after_chunk_id": None if left == OPEN_EDGE else left,
        "before_chunk_id": None if right == OPEN_EDGE else right,
    }


def place[O: _Order](
    cli: CliContext, path: str, chunk_id: str, placement: dict[str, object], answer: TypeAdapter[O]
) -> None:
    """Post ``placement`` for ``chunk_id`` and report the whole-list position it landed at, between its neighbours.

    Every refusal is the hub's own words, with the context that the placement options need a hub serving ``path``."""
    operation = f"POST {path.removeprefix('/api')}"
    try:
        resp = cli.post(path, operation, json_body={"chunk_id": chunk_id, "placement": placement})
    except click.ClickException as exc:
        raise click.ClickException(
            f"{exc.message} ({operation}: the placement options need a hub that serves it)"
        ) from exc
    _, order = cli.decode(resp, answer, operation)
    entries = list(order.entries)
    index = next(i for i, entry in enumerate(entries) if entry.chunk_id == chunk_id)
    left = f"after {entries[index - 1].chunk_id}" if index > 0 else "at the front"
    right = f"before {entries[index + 1].chunk_id}" if index + 1 < len(entries) else "at the end"
    cli.finish(
        resp, f"moved {chunk_id} to position {entries[index].position} ({left}, {right})", operation, answer=answer
    )
