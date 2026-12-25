"""``blizzard hub status`` — the fleet view: every chunk, the runners, and open questions."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import click
from pydantic import TypeAdapter

from winter_fleet.foundation.roles import dto
from winter_fleet.hub.cli.command import FleetCommand
from winter_fleet.hub.cli.context import CliContext
from winter_fleet.hub.cli.project_option import project_query
from winter_fleet.hub.cli.views import CHUNK_PAGE, ChunkLine, Cost, QuestionLine, RunnerLine
from winter_fleet.wire.chunk import ChunksPageView, ChunkSummary
from winter_fleet.wire.fleet import FleetSpendView
from winter_fleet.wire.question import QuestionView
from winter_fleet.wire.runner import RunnerRegistryListResponse, RunnerRegistryView

_CHUNKS = TypeAdapter(ChunksPageView)
_RUNNERS = TypeAdapter(RunnerRegistryListResponse)
_QUESTIONS = TypeAdapter(list[QuestionView])
_SPEND = TypeAdapter(FleetSpendView)

# The since-the-beginning-of-time cutoff `hub status` passes ``GET /api/spend``.
_FLEET_SPEND_SINCE = "1970-01-01T00:00:00+00:00"


@dto
@dataclass(frozen=True)
class FleetStatus:
    chunks: list[ChunkSummary]
    runners: list[RunnerRegistryView]
    questions: list[QuestionView]
    spend: FleetSpendView

    def lines(self) -> Iterator[str]:
        yield f"chunks ({len(self.chunks)}):"
        for chunk in self.chunks:
            yield f"  {ChunkLine(chunk, prefer_node_name=False).line()}"
        yield f"\nrunners ({len(self.runners)}):"
        for runner in self.runners:
            yield f"  {RunnerLine(runner).line()}"
        yield f"\nopen questions ({len(self.questions)}):"
        for question in self.questions:
            yield f"  {QuestionLine(question).line()}"
        yield f"\nfleet spend (all time): {Cost.of(self.spend).rendered}"


@click.command(cls=FleetCommand, collaborators={"cli": CliContext})
@click.option(
    "--project",
    "project",
    default=None,
    metavar="PROJECT",
    help="Show only this project's chunks, their open questions and its spend, by id or slug; the runners are "
    "the whole fleet. Without it, every project of the tenant is shown.",
)
def status(cli: CliContext, project: str | None) -> None:
    """The fleet view: every chunk with its derived status, the runners, and open questions."""
    lens = project_query(project)
    chunk_pairs = cli.get_all(
        "/api/chunks",
        "GET /chunks",
        page=_CHUNKS,
        rows=lambda p: p.chunks,
        key="chunks",
        params=lens,
        limit=CHUNK_PAGE,
    )
    raw_runners, registry = cli.decode(cli.get("/api/runners", "GET /runners"), _RUNNERS, "GET /runners")
    raw_questions, questions = cli.decode(
        cli.get("/api/questions", "GET /questions", params=lens), _QUESTIONS, "GET /questions"
    )
    raw_spend, spend = cli.decode(
        cli.get("/api/spend", "GET /spend", params={"since": _FLEET_SPEND_SINCE} | lens), _SPEND, "GET /spend"
    )
    view = FleetStatus(
        chunks=[row for _, row in chunk_pairs],
        runners=registry.runners,
        questions=questions,
        spend=spend,
    )
    cli.show(
        {
            "chunks": [raw for raw, _ in chunk_pairs],
            "runners": raw_runners,
            "questions": raw_questions,
            "spend": raw_spend,
        },
        view,
    )
