"""``blizzard runner transcript list|get`` (unit tier) — pure clients of the runner's local transcript routes, reached
through the host's runner list."""

from __future__ import annotations

import json
import subprocess
import sys

import click.exceptions
import httpx2
import pytest
from click.testing import CliRunner, Result

from tests.support.transcript_bodies import content_body, index_body
from tests.support.worker_http import Bound, bind_transport
from winter_fleet.runner.cli import runner as runner_group
from winter_fleet.wire.transcript_segment import TRANSCRIPT_OWNER_UNAVAILABLE, TRANSCRIPT_SEGMENT_NOT_FOUND

_URL = "http://runner.local:8500"
_RUNNERS = {"items": [{"name": "local", "runner_id": "rn_1", "state": "serving", "served": True}]}


def _daemon(get_status: int = 200, detail: str = "", kind: str | None = None) -> tuple[Bound, list[str]]:
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        seen.append(path)
        if path == "/api/host/runners":
            return httpx2.Response(200, json=_RUNNERS)
        if path == "/runners/rn_1/api/chunks/ch_1/transcripts":
            return httpx2.Response(200, json=index_body("ch_1", "sg_1"))
        if path == "/runners/rn_1/api/chunks/ch_1/transcripts/sg_1":
            if get_status == 200:
                return httpx2.Response(200, json=content_body("sg_1"))
            return httpx2.Response(get_status, json={"detail": detail, **({"type": kind} if kind else {})})
        return httpx2.Response(404, json={"detail": "unknown segment"})

    return bind_transport(handler), seen


def _run(bound: Bound, *argv: str) -> Result:
    return bound.runner.invoke(runner_group, ["transcript", *argv, "--runner-url", _URL])


def test_list_prints_the_segments_this_runner_holds_and_json_prints_the_body() -> None:
    bound, seen = _daemon()

    listed = _run(bound, "list", "ch_1")
    raw = _run(bound, "list", "ch_1", "--json")

    assert listed.exit_code == 0, listed.output
    assert listed.output.split()[0] == "sg_1"
    assert json.loads(raw.output) == index_body("ch_1", "sg_1")
    assert "/runners/rn_1/api/chunks/ch_1/transcripts" in seen


def test_get_renders_the_turns_and_show_resolves_to_it() -> None:
    bound, _ = _daemon()

    got = _run(bound, "get", "ch_1", "sg_1")
    shown = _run(bound, "show", "ch_1", "sg_1")

    assert got.exit_code == 0, got.output
    assert got.output.splitlines()[0] == "sg_1  final"
    assert shown.output == got.output


def test_get_maps_an_absent_segment_and_an_unavailable_harness() -> None:
    absent = _run(_daemon(404, "unknown segment sg_1", TRANSCRIPT_SEGMENT_NOT_FOUND)[0], "get", "ch_1", "sg_1")
    unavailable = _run(
        _daemon(503, "harness opencode is not installed", TRANSCRIPT_OWNER_UNAVAILABLE)[0], "get", "ch_1", "sg_1"
    )

    assert absent.exit_code == 1
    assert "holds no segment sg_1 for chunk ch_1" in absent.output
    assert unavailable.exit_code == 1
    assert "segment sg_1 cannot be read here: harness opencode is not installed" in unavailable.output


@pytest.mark.parametrize("status", [404, 503])
def test_get_shows_an_untyped_refusal_in_the_runners_own_words(status: int) -> None:
    result = _run(_daemon(status, "the runner's reason")[0], "get", "ch_1", "sg_1")

    assert result.exit_code == 1
    assert "transcript get: the runner's reason" in result.output
    assert "holds no segment" not in result.output
    assert "cannot be read here" not in result.output


@pytest.mark.skipif(not hasattr(click.exceptions, "NoSuchCommand"), reason="click suggests verbs from 8.4")
@pytest.mark.parametrize(("typed", "meant"), [("reshp", "reship"), ("backfil", "backfill"), ("lis", "list")])
def test_a_mistyped_verb_is_answered_with_the_one_it_meant(typed: str, meant: str) -> None:
    result = CliRunner().invoke(runner_group, ["transcript", typed])

    assert result.exit_code == 2, result.output
    assert f"No such command '{typed}'. Did you mean '{meant}'?" in result.output


def test_the_group_loads_on_a_click_without_the_unknown_verb_error() -> None:
    """The declared click floor predates ``NoSuchCommand``, which the lock's version carries."""
    code = """
import click.exceptions
from click.testing import CliRunner
vars(click.exceptions).pop("NoSuchCommand", None)
from winter_fleet.runner.cli import runner
for argv in (["--help"], ["transcript", "--help"], ["transcript", "reship", "--help"]):
    result = CliRunner().invoke(runner, argv)
    assert result.exit_code == 0, (argv, result.output, result.exception)
result = CliRunner().invoke(runner, ["transcript", "reshp"])
assert result.exit_code == 2 and "No such command 'reshp'." in result.output, result.output
"""
    run = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)

    assert run.returncode == 0, run.stderr
