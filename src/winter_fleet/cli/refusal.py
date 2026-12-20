"""How a CLI process reads a hub refusal: the one adapter from a ``Response`` to the shared problem reading."""

from __future__ import annotations

from winter_fleet.cli.collaborators import Response
from winter_fleet.wire.problem_reading import ProblemReading, read_problem

#: A reading of a response whose body is not JSON, or has no refusal members.
_EMPTY = read_problem(None)


def refusal_of(resp: Response) -> ProblemReading:
    """The reading of ``resp``'s body; the empty reading when the body is not JSON."""
    try:
        return read_problem(resp.json())
    except ValueError:
        return _EMPTY


def missing_route(resp: Response) -> bool:
    """A plain 404 from a peer predating a route, not a typed or legacy-coded refusal."""
    if resp.status_code != 404:
        return False
    reading = refusal_of(resp)
    return reading.type is None and reading.legacy_code is None
