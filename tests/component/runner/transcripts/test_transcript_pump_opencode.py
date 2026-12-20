"""``TranscriptPump`` driven against the real ``OpenCodeTranscriptSource`` (blocking)
— component tier. The unit-tier tests in ``tests/unit/runner/harness/opencode/transcript/test_source.py`` prove
the source itself ships a ``LateToolOutput`` patch, not a duplicate turn, on a pending tool
call's completion; this file proves the SAME scenario end to end through the pump, mirroring
``tests/component/runner/transcripts/test_transcript_pump.py::test_a_result_whose_call_shipped_last_window_rides_as_an_output_patch``
for Claude Code's own late-output case."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from tests.support.opencode_export_fakes import (
    FakeExporter,
    assistant_message,
    error_factory,
    opencode_export,
    tool_part,
    user_message,
)
from tests.support.repo_files import repo_root
from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    make_context,
    make_store,
)
from tests.support.runner_mint import new_mint
from tests.support.spawn_records import record_spawn_in_unit
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.opencode.section import OPENCODE_HARNESS_ID
from winter_fleet.runner.harness.opencode.transcript.export import OpenCodeExportError
from winter_fleet.runner.harness.opencode.transcript.transcript_source import OpenCodeTranscriptSource
from winter_fleet.runner.harness.registry import HarnessBinding, HarnessRegistry
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.loop.context import LoopConfig, LoopContext
from winter_fleet.runner.transcripts.transcript_pump import TranscriptPump

_NOW = datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC)


def _registry(harness: FakeHarness, source: OpenCodeTranscriptSource) -> HarnessRegistry:
    return HarnessRegistry({OPENCODE_HARNESS_ID: HarnessBinding(adapter=harness, transcript_source=source)})


def _open_segment(ctx: LoopContext) -> str:
    ctx.stores.environments.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW)
    ctx.stores.lease_record.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    record_spawn_in_unit(
        ctx.stores,
        "lease_1",
        pid=1,
        process_start_time="1",
        session=SessionReference(OPENCODE_HARNESS_ID, "sess-1"),
        spawned_at=_NOW,
    )
    return ctx.stores.transcript_ledger.open_transcript_segments()[0].segment_id


def _shipped_turns(ctx: LoopContext) -> list[dict[str, Any]]:
    return [
        turn
        for delta in ctx.stores.transcript_ledger.pending_transcript_outbound(limit=50)
        if not delta.final
        for turn in json.loads(delta.payload)["turns"]
    ]


def test_a_pending_tool_call_completing_on_a_later_window_never_ships_twice() -> None:
    """End to end: a real ``OpenCodeTranscriptSource`` reading a pending tool call,
    then its completion on a later tick, ships exactly ONE full tool turn (the pending one)
    plus one output-patch turn — never the completed call a second time."""
    exporter = FakeExporter(
        {
            "sess-1": opencode_export(
                "sess-1",
                [
                    user_message("sess-1", "m-user", []),
                    assistant_message(
                        "sess-1",
                        "m-asst",
                        [tool_part("sess-1", "m-asst", "p-tool", call_id="call-1", status="pending")],
                    ),
                ],
            )
        }
    )
    source = OpenCodeTranscriptSource(exporter, error_factory())
    store = make_store("sqlite://")
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-1", pid=1, process_start_time="1", pgid=1),
        verdict=None,
        transcript_source=source,
    )
    ctx = make_context(
        store,
        hub=FakeHub(),
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        config=LoopConfig(runner_name="r1", runner_id=FIXTURE_RUNNER_ID, transcripts_ship=True),
    )
    ctx = replace(ctx, harnesses=_registry(harness, source))
    _open_segment(ctx)

    TranscriptPump(ctx).run()

    shipped_first = _shipped_turns(ctx)
    [pending_turn] = [t for t in shipped_first if t["kind"] == "tool"]
    assert pending_turn["tool"]["tool_use_id"] == "call-1"
    assert pending_turn["tool"]["output"] is None
    assert pending_turn["tool"].get("output_patch") is not True

    exporter.scripts["sess-1"] = opencode_export(
        "sess-1",
        [
            user_message("sess-1", "m-user", []),
            assistant_message(
                "sess-1",
                "m-asst",
                [tool_part("sess-1", "m-asst", "p-tool", call_id="call-1", status="completed", output="done")],
            ),
        ],
    )

    TranscriptPump(ctx).run()

    every_shipped_turn = _shipped_turns(ctx)
    tool_turns = [t for t in every_shipped_turn if t["kind"] == "tool"]
    # Exactly two turns ever shipped for this one call: the original pending turn, and its
    # output patch — never a second, full "completed" turn duplicating the first.
    assert len(tool_turns) == 2
    full_calls = [t for t in tool_turns if t["tool"].get("output_patch") is not True]
    patches = [t for t in tool_turns if t["tool"].get("output_patch") is True]
    assert len(full_calls) == 1
    [patch] = patches
    assert patch["tool"]["tool_use_id"] == "call-1"
    assert patch["tool"]["output"] == "done"

    # A third, unchanged tick ships nothing further at all.
    TranscriptPump(ctx).run()
    assert len(_shipped_turns(ctx)) == len(every_shipped_turn)


def test_an_unresolved_child_sidechain_is_visible_and_picked_up_on_a_later_window() -> None:
    """End to end: a child session export that fails once, then succeeds, surfaces
    as an unlinked sidechain (never lost) and is picked up through the pump's own
    cross-window agent-id route once it resolves — never a duplicate on a further tick."""
    root = opencode_export(
        "root-1",
        [
            assistant_message(
                "root-1",
                "m-asst",
                [
                    tool_part(
                        "root-1",
                        "m-asst",
                        "p-task",
                        call_id="call-task",
                        tool="task",
                        output="done",
                        metadata={"sessionID": "child-1"},
                    )
                ],
            )
        ],
    )
    exporter = FakeExporter({"root-1": root, "child-1": OpenCodeExportError("gone")})
    source = OpenCodeTranscriptSource(exporter, error_factory())
    store = make_store("sqlite://")
    harness = FakeHarness(
        handle=WorkerHandle(session_id="root-1", pid=1, process_start_time="1", pgid=1),
        verdict=None,
        transcript_source=source,
    )
    ctx = make_context(
        store,
        hub=FakeHub(),
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        config=LoopConfig(runner_name="r1", runner_id=FIXTURE_RUNNER_ID, transcripts_ship=True),
    )
    ctx = replace(ctx, harnesses=_registry(harness, source))
    ctx.stores.environments.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW)
    ctx.stores.lease_record.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    record_spawn_in_unit(
        ctx.stores,
        "lease_1",
        pid=1,
        process_start_time="1",
        session=SessionReference(OPENCODE_HARNESS_ID, "root-1"),
        spawned_at=_NOW,
    )

    TranscriptPump(ctx).run()

    # Nothing ships to the hub yet — no parent is confirmed — but it stays a live retry, not
    # a dropped one: exactly one WARNING event, no more, per the pump's own latch.
    fact_events = ctx.stores.outbound.pending_outbound()
    assert fact_events[0].kind == "lease.minted"
    kinds = [json.loads(e.payload)["kind"] for e in fact_events[1:]]
    assert kinds.count("transcript-sidechain-dropped") == 1
    assert [t for t in _shipped_turns(ctx) if t["kind"] == "sidechain"] == []

    exporter.scripts["child-1"] = opencode_export(
        "child-1", [user_message("child-1", "m-child-user", [])], parent_id="root-1"
    )

    TranscriptPump(ctx).run()

    [linked] = [t for t in _shipped_turns(ctx) if t["kind"] == "sidechain"]
    assert linked["sidechain"]["agent_id"] == "child-1"
    assert linked["sidechain"]["parent_tool_use_id"] == "call-task"

    # A further, unchanged tick never re-ships the same conversation again.
    shipped_before = _shipped_turns(ctx)
    TranscriptPump(ctx).run()
    assert _shipped_turns(ctx) == shipped_before


def test_a_live_capture_ships_a_timestamp_on_every_turn_and_sidechain_turn() -> None:
    capture = repo_root() / "src/winter_fleet/runner/harness/contracts/opencode/1.18.32"
    children = ["ses_f6070f70bffeyvhNqEiKNcjN1F", "ses_f6058d7ddffew6JulFmKVefJx1"]
    scripts: dict[str, str | Exception] = {"sess-1": (capture / "root_export.json").read_text()}
    scripts.update({child: (capture / f"child_{child}.json").read_text() for child in children})
    exporter = FakeExporter(scripts)
    source = OpenCodeTranscriptSource(exporter, error_factory())
    store = make_store("sqlite://")
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-1", pid=1, process_start_time="1", pgid=1),
        verdict=None,
        transcript_source=source,
    )
    ctx = make_context(
        store,
        hub=FakeHub(),
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        config=LoopConfig(runner_name="r1", runner_id=FIXTURE_RUNNER_ID, transcripts_ship=True),
    )
    ctx = replace(ctx, harnesses=_registry(harness, source))
    _open_segment(ctx)

    TranscriptPump(ctx).run()

    shipped = _shipped_turns(ctx)
    sidechain_turns = [turn for t in shipped if t.get("sidechain") for turn in t["sidechain"]["turns"]]
    assert shipped
    assert sidechain_turns
    assert all(t["timestamp"] is not None for t in [*shipped, *sidechain_turns])
