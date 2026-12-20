"""``blizzard hub analytics summary`` — a pure client of the eleven
read rollup routes driven with the client factory stubbed (unit tier): each response shape's
rendering, ``--json``, the per-dataset filter-applicability guards, and
``--ndjson``'s spend-chunks-only guard plus its incompatible-flag guards (mirroring
``events``)."""

from __future__ import annotations

import contextlib
import json
from collections.abc import Generator, Iterator

import httpx2
import pytest
from click.testing import CliRunner

from tests.support.worker_http import bind_stubs
from winter_fleet.hub.cli import hub as hub_group
from winter_fleet.hub.cli.analytics import named_key
from winter_fleet.wire.analytics import AnalyticsCountView


class _FakeResponse:
    def __init__(self, status_code: int, payload: object | None = None) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> object:
        if self._payload is None:
            raise ValueError("no JSON body")
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx2.Request("GET", "http://hub.test")
            raise httpx2.HTTPStatusError(
                "error", request=request, response=httpx2.Response(self.status_code, request=request)
            )


class _FakeStreamResponse(_FakeResponse):
    def __init__(self, status_code: int, lines: list[str] | None = None, payload: object | None = None) -> None:
        super().__init__(status_code, payload)
        self._lines = lines or []

    def read(self) -> None:
        pass

    def iter_lines(self) -> Iterator[str]:
        yield from self._lines


def _stream_returning(resp: _FakeStreamResponse):
    @contextlib.contextmanager
    def fake_stream(method: str, url: str, **kwargs: object) -> Generator[_FakeStreamResponse]:
        yield resp

    return fake_stream


def _get_returning(body: object):
    calls: list[dict[str, str]] = []

    def fake_get(url: str, *, params: dict[str, str] | None = None, timeout: float, **_: object) -> _FakeResponse:
        calls.append(params or {})
        return _FakeResponse(200, body)

    return fake_get, calls


# --- one Listing per distinct response shape ------------------------------------------


def test_counts_dataset_renders_the_counts_shape() -> None:
    fake_get, _ = _get_returning({"counts": [{"key": "src/a.py", "count": 3}]})
    bound = bind_stubs(get=fake_get)

    result = bound.runner.invoke(hub_group, ["analytics", "summary", "counts-files"])

    assert result.exit_code == 0, result.output
    assert "src/a.py: 3" in result.output


def test_durations_dataset_renders_the_durations_shape() -> None:
    fake_get, _ = _get_returning(
        {"durations": [{"key": "nd_build", "completed_steps": 2, "total_seconds": 90.0, "avg_seconds": 45.0}]}
    )
    bound = bind_stubs(get=fake_get)

    result = bound.runner.invoke(hub_group, ["analytics", "summary", "durations-nodes"])

    assert result.exit_code == 0, result.output
    assert "nd_build" in result.output
    assert "steps=2" in result.output
    assert "avg=45.0s" in result.output


def test_spend_dataset_renders_the_spend_shape() -> None:
    fake_get, _ = _get_returning(
        {
            "spend": [
                {
                    "key": "nd_build",
                    "input_tokens": 100,
                    "output_tokens": 50,
                    "cache_read_tokens": 0,
                    "cache_create_tokens": 0,
                    "cost_usd": 1.5,
                    "cost_partial": False,
                }
            ]
        }
    )
    bound = bind_stubs(get=fake_get)

    result = bound.runner.invoke(hub_group, ["analytics", "summary", "spend-nodes"])

    assert result.exit_code == 0, result.output
    assert "nd_build" in result.output
    assert "$1.50" in result.output


def test_spend_chunks_dataset_renders_the_chunk_spend_shape() -> None:
    fake_get, _ = _get_returning(
        {
            "spend": [
                {
                    "chunk_id": "ch_1",
                    "input_tokens": 10,
                    "output_tokens": 5,
                    "cache_read_tokens": 0,
                    "cache_create_tokens": 0,
                    "cost_usd": 0.02,
                    "cost_partial": True,
                }
            ],
            "next_cursor": None,
        }
    )
    bound = bind_stubs(get=fake_get)

    result = bound.runner.invoke(hub_group, ["analytics", "summary", "spend-chunks"])

    assert result.exit_code == 0, result.output
    assert "ch_1" in result.output
    assert "$0.02+" in result.output


def test_a_spend_row_carrying_an_estimate_folds_it_into_the_one_cost_figure() -> None:
    fake_get, _ = _get_returning(
        {
            "spend": [
                {
                    "key": "nd_build",
                    "input_tokens": 100,
                    "output_tokens": 50,
                    "cache_read_tokens": 0,
                    "cache_create_tokens": 0,
                    "cost_usd": 0.0,
                    "cost_partial": False,
                    "estimated_cost_usd": 0.75,
                }
            ]
        }
    )
    bound = bind_stubs(get=fake_get)

    result = bound.runner.invoke(hub_group, ["analytics", "summary", "spend-nodes"])

    assert result.exit_code == 0, result.output
    assert "nd_build  ~$0.75  in=100" in result.output


def test_a_spend_row_with_no_estimate_carries_no_tilde() -> None:
    fake_get, _ = _get_returning(
        {
            "spend": [
                {
                    "key": "nd_build",
                    "input_tokens": 100,
                    "output_tokens": 50,
                    "cache_read_tokens": 0,
                    "cache_create_tokens": 0,
                    "cost_usd": 1.5,
                    "cost_partial": False,
                    "estimated_cost_usd": None,
                }
            ]
        }
    )
    bound = bind_stubs(get=fake_get)

    result = bound.runner.invoke(hub_group, ["analytics", "summary", "spend-nodes"])

    assert result.exit_code == 0, result.output
    assert "$1.50" in result.output
    assert "~$" not in result.output


def test_outcomes_dataset_renders_the_outcomes_shape() -> None:
    fake_get, _ = _get_returning(
        {"outcomes": [{"node_id": "nd_build", "choice_counts": {"pass": 3, "fail": 1}, "attempt_failures": 2}]}
    )
    bound = bind_stubs(get=fake_get)

    result = bound.runner.invoke(hub_group, ["analytics", "summary", "outcomes-nodes"])

    assert result.exit_code == 0, result.output
    assert "nd_build" in result.output
    assert "pass=3" in result.output
    assert "attempt_failures=2" in result.output


def test_json_prints_the_raw_envelope() -> None:
    body = {"counts": [{"key": "wf-commit", "count": 1}]}
    fake_get, _ = _get_returning(body)
    bound = bind_stubs(get=fake_get)

    result = bound.runner.invoke(hub_group, ["analytics", "summary", "counts-skills", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == body


# --- the per-dataset filter-applicability table -----------------------------------


def test_a_filter_the_dataset_does_not_expose_is_refused() -> None:
    bound = bind_stubs(get=lambda *a, **k: pytest.fail("must not reach the hub"))

    # counts-nodes does not offer --node (it would select a single group).
    result = bound.runner.invoke(hub_group, ["analytics", "summary", "counts-nodes", "--node", "nd_build"])

    assert result.exit_code != 0
    assert "--node does not apply to dataset 'counts-nodes'" in result.output


def test_kind_is_refused_for_a_fixed_kind_dataset() -> None:
    bound = bind_stubs(get=lambda *a, **k: pytest.fail("must not reach the hub"))

    result = bound.runner.invoke(hub_group, ["analytics", "summary", "counts-files", "--kind", "file_read"])

    assert result.exit_code != 0
    assert "--kind does not apply to dataset 'counts-files'" in result.output


def test_extractor_version_is_refused_for_an_operational_dataset() -> None:
    bound = bind_stubs(get=lambda *a, **k: pytest.fail("must not reach the hub"))

    result = bound.runner.invoke(hub_group, ["analytics", "summary", "durations-nodes", "--extractor-version", "v2"])

    assert result.exit_code != 0
    assert "--extractor-version does not apply to dataset 'durations-nodes'" in result.output


@pytest.mark.parametrize(
    "dataset",
    [
        "durations-nodes",
        "durations-graphs",
        "spend-nodes",
        "spend-graphs",
        "spend-models",
        "spend-chunks",
        "outcomes-nodes",
    ],
)
def test_the_usage_provenance_filters_apply_to_every_operational_dataset(dataset: str) -> None:
    fake_get, calls = _get_returning({"spend": [], "durations": [], "outcomes": [], "next_cursor": None})
    bound = bind_stubs(get=fake_get)

    result = bound.runner.invoke(
        hub_group,
        [
            "analytics",
            "summary",
            dataset,
            "--model",
            "m-a",
            "--harness-id",
            "claude_code",
            "--harness-version",
            "1.0",
            "--effort",
            "high",
        ],
    )

    assert result.exit_code == 0, result.output
    assert (calls[0]["model"], calls[0]["harness_id"], calls[0]["harness_version"], calls[0]["effort"]) == (
        "m-a",
        "claude_code",
        "1.0",
        "high",
    )


def test_spend_models_renders_a_model_row_and_takes_no_paging_flags() -> None:
    row = {
        "key": "m-a",
        "input_tokens": 3,
        "output_tokens": 2,
        "cache_read_tokens": 1,
        "cache_create_tokens": 0,
        "cost_usd": 0.5,
        "cost_partial": False,
        "estimated_cost_usd": None,
        "graph_name": None,
        "node_name": None,
    }
    fake_get, calls = _get_returning({"spend": [row]})
    bound = bind_stubs(get=fake_get)

    result = bound.runner.invoke(hub_group, ["analytics", "summary", "spend-models"])

    assert result.exit_code == 0, result.output
    assert result.output.startswith("m-a  ") and "in=3 out=2" in result.output
    assert "limit" not in calls[0]
    for flag in (["--cursor", "c"], ["--limit", "5"], ["--ndjson"]):
        refused = bound.runner.invoke(hub_group, ["analytics", "summary", "spend-models", *flag])
        assert f"{flag[0]} does not apply to dataset 'spend-models'" in refused.output


def test_cursor_is_refused_outside_spend_chunks() -> None:
    bound = bind_stubs(get=lambda *a, **k: pytest.fail("must not reach the hub"))

    result = bound.runner.invoke(hub_group, ["analytics", "summary", "spend-nodes", "--cursor", "cur_1"])

    assert result.exit_code != 0
    assert "--cursor does not apply to dataset 'spend-nodes'" in result.output


def test_a_scope_filter_applies_to_every_dataset() -> None:
    fake_get, calls = _get_returning({"outcomes": []})
    bound = bind_stubs(get=fake_get)

    result = bound.runner.invoke(hub_group, ["analytics", "summary", "outcomes-nodes", "--graph", "gr_1"])

    assert result.exit_code == 0, result.output
    assert calls[0]["graph_id"] == "gr_1"


def test_the_default_limit_is_200_for_spend_chunks_only() -> None:
    fake_get, calls = _get_returning({"spend": [], "next_cursor": None})
    bound = bind_stubs(get=fake_get)

    result = bound.runner.invoke(hub_group, ["analytics", "summary", "spend-chunks"])

    assert result.exit_code == 0, result.output
    assert calls[0]["limit"] == "200"


def test_counts_files_sends_no_limit_unless_given_and_notes_the_top_n_when_it_is() -> None:
    fake_get, calls = _get_returning({"counts": [{"key": "src/a.py", "count": 3}]})
    bound = bind_stubs(get=fake_get)

    plain = bound.runner.invoke(hub_group, ["analytics", "summary", "counts-files"])
    limited = bound.runner.invoke(hub_group, ["analytics", "summary", "counts-files", "--limit", "2"])
    as_json = bound.runner.invoke(hub_group, ["analytics", "summary", "counts-files", "--limit", "2", "--json"])

    assert "limit" not in calls[0]
    assert "top at most" not in plain.output
    assert calls[1]["limit"] == "2"
    assert "top at most 2 paths; other paths may be omitted" in limited.output
    assert json.loads(as_json.output) == {"counts": [{"key": "src/a.py", "count": 3}]}


def test_counts_files_top_n_still_refuses_a_cursor_and_ndjson() -> None:
    bound = bind_stubs(get=lambda *a, **k: pytest.fail("must not reach the hub"))

    for flag in (["--cursor", "c"], ["--ndjson"]):
        refused = bound.runner.invoke(hub_group, ["analytics", "summary", "counts-files", "--limit", "2", *flag])
        assert f"{flag[0]} does not apply to dataset 'counts-files'" in refused.output


def test_non_paginated_datasets_get_no_limit_param() -> None:
    fake_get, calls = _get_returning({"outcomes": []})
    bound = bind_stubs(get=fake_get)

    result = bound.runner.invoke(hub_group, ["analytics", "summary", "outcomes-nodes"])

    assert result.exit_code == 0, result.output
    assert "limit" not in calls[0]


# --- --ndjson: spend-chunks only, and the same incompatible-flag guards ----------------


def test_ndjson_streams_spend_chunks() -> None:
    resp = _FakeStreamResponse(200, lines=['{"chunk_id": "ch_1"}'])
    bound = bind_stubs(
        stream=_stream_returning(resp), get=lambda *a, **k: pytest.fail("--ndjson must not hit the paged route")
    )

    result = bound.runner.invoke(hub_group, ["analytics", "summary", "spend-chunks", "--ndjson"])

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == ['{"chunk_id": "ch_1"}']


def test_ndjson_is_refused_outside_spend_chunks() -> None:
    bound = bind_stubs(
        stream=lambda *a, **k: pytest.fail("must not reach the hub"),
        get=lambda *a, **k: pytest.fail("must not reach the hub"),
    )

    result = bound.runner.invoke(hub_group, ["analytics", "summary", "spend-nodes", "--ndjson"])

    assert result.exit_code != 0
    assert "--ndjson does not apply to dataset 'spend-nodes'" in result.output


def test_ndjson_rejects_json_on_spend_chunks() -> None:
    bound = bind_stubs(stream=lambda *a, **k: pytest.fail("must not reach the hub"))

    result = bound.runner.invoke(hub_group, ["analytics", "summary", "spend-chunks", "--ndjson", "--json"])

    assert result.exit_code != 0
    assert "--ndjson is incompatible with --json" in result.output


def test_ndjson_rejects_cursor_on_spend_chunks() -> None:
    bound = bind_stubs(stream=lambda *a, **k: pytest.fail("must not reach the hub"))

    result = bound.runner.invoke(hub_group, ["analytics", "summary", "spend-chunks", "--ndjson", "--cursor", "cur_1"])

    assert result.exit_code != 0
    assert "--ndjson is incompatible with --cursor" in result.output


def test_ndjson_rejects_limit_on_spend_chunks() -> None:
    bound = bind_stubs(stream=lambda *a, **k: pytest.fail("must not reach the hub"))

    result = bound.runner.invoke(hub_group, ["analytics", "summary", "spend-chunks", "--ndjson", "--limit", "10"])

    assert result.exit_code != 0
    assert "--ndjson is incompatible with --limit" in result.output


# --- an unknown dataset is refused by click.Choice ------------------------------------


def test_an_unknown_dataset_is_rejected() -> None:
    result = CliRunner().invoke(hub_group, ["analytics", "summary", "not-a-real-dataset"])

    assert result.exit_code != 0
    assert "not-a-real-dataset" in result.output


def test_named_key_prints_the_names_beside_an_id_and_not_beside_a_rolled_up_name() -> None:
    assert named_key(AnalyticsCountView(key="nd_1", count=1, graph_name="adv", node_name="build")) == "nd_1 (adv/build)"
    assert named_key(AnalyticsCountView(key="gr_1", count=1, graph_name="adv")) == "gr_1 (adv)"
    assert named_key(AnalyticsCountView(key="adv/build", count=1, graph_name="adv", node_name="build")) == "adv/build"
    assert named_key(AnalyticsCountView(key="nd_gone", count=1)) == "nd_gone"
    assert named_key(AnalyticsCountView(key="src/a.py", count=1)) == "src/a.py"


def test_duration_and_outcome_rows_print_their_names_beside_the_id() -> None:
    durations: dict[str, object] = {
        "durations": [
            {
                "key": "nd_build",
                "completed_steps": 1,
                "total_seconds": 1.0,
                "avg_seconds": 1.0,
                "graph_name": "adv",
                "node_name": "build",
            },
            {"key": "gr_1", "completed_steps": 1, "total_seconds": 1.0, "avg_seconds": 1.0, "graph_name": "adv"},
        ]
    }
    outcomes: dict[str, object] = {
        "outcomes": [
            {
                "node_id": "nd_review",
                "choice_counts": {},
                "attempt_failures": 1,
                "graph_name": "adv",
                "node_name": "review",
            },
            {
                "node_id": "adv/review",
                "choice_counts": {},
                "attempt_failures": 1,
                "graph_name": "adv",
                "node_name": "review",
            },
        ]
    }

    cases: list[tuple[str, dict[str, object], list[str]]] = [
        ("durations-nodes", durations, ["nd_build (adv/build)  steps=1", "gr_1 (adv)  steps=1"]),
        ("outcomes-nodes", outcomes, ["nd_review (adv/review)  choices=", "adv/review  choices="]),
    ]
    for dataset, body, expected in cases:
        fake_get, _ = _get_returning(body)
        result = bind_stubs(get=fake_get).runner.invoke(hub_group, ["analytics", "summary", dataset])
        assert result.exit_code == 0, result.output
        for line in expected:
            assert line in result.output, (dataset, result.output)


@pytest.mark.parametrize(
    "dataset",
    ["counts-nodes", "spend-nodes", "spend-graphs", "durations-nodes", "durations-graphs", "outcomes-nodes"],
)
def test_by_name_is_sent_for_every_node_and_graph_dataset(dataset: str) -> None:
    fake_get, calls = _get_returning({"counts": [], "spend": [], "durations": [], "outcomes": []})
    bound = bind_stubs(get=fake_get)

    plain = bound.runner.invoke(hub_group, ["analytics", "summary", dataset])
    folded = bound.runner.invoke(hub_group, ["analytics", "summary", dataset, "--by-name"])

    assert plain.exit_code == 0, plain.output
    assert folded.exit_code == 0, folded.output
    assert "by_name" not in calls[0]
    assert calls[1]["by_name"] == "true"


@pytest.mark.parametrize(
    "dataset", ["counts-files", "counts-skills", "counts-agent-types", "spend-models", "spend-chunks"]
)
def test_by_name_is_refused_for_every_other_dataset(dataset: str) -> None:
    bound = bind_stubs(get=lambda *a, **k: pytest.fail("must not reach the hub"))

    result = bound.runner.invoke(hub_group, ["analytics", "summary", dataset, "--by-name"])

    assert result.exit_code != 0
    assert f"--by-name does not apply to dataset '{dataset}'" in result.output
