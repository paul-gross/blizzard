"""Skew at the fact boundary: old producers, new fields, and unknown kinds."""

from __future__ import annotations

from copy import deepcopy

import pytest
from fastapi import FastAPI

from winter_fleet.foundation import fact_kinds
from winter_fleet.foundation.fact_payloads import PauseReported, QuestionAskedFactPayload, UsageRecorded
from winter_fleet.tools.compat.surfaces.wire import classify_spec_diff
from winter_fleet.wire.facts import RawFact, RunnerFactBatch

_MINIMAL: dict[str, dict[str, object]] = {
    "lease.minted": {"chunk_id": "c", "epoch": 1},
    "escalation.recorded": {"chunk_id": "c", "epoch": 1},
    "question.asked": {"chunk_id": "c", "epoch": 1, "question_id": "q", "question": "Which?"},
    "answer.delivered": {"chunk_id": "c", "question_id": "q"},
    "requeue.noted": {"chunk_id": "c"},
    "runner.locally_paused": {},
    "runner.locally_resumed": {},
    "usage.recorded": {
        "chunk_id": "c",
        "node_id": "n",
        "epoch": 1,
        "kind": "agent",
        "model": "m",
        "input_tokens": 1,
        "output_tokens": 2,
        "cache_read_tokens": 3,
        "cache_create_tokens": 4,
    },
    "event.recorded": {"kind": "command-failed", "severity": "warning"},
    "external_subscription_usage.sampled": {},
    "external_subscription_usage.missed": {},
}


@pytest.mark.parametrize("kind", sorted(_MINIMAL))
def test_deployed_payload_and_future_keys(kind: str) -> None:
    payload = _MINIMAL[kind]
    batch = RunnerFactBatch.model_validate({"facts": [{"seq": 1, "kind": kind, "payload": {**payload, "future": 42}}]})
    fact = batch.facts[0]
    assert not isinstance(fact, RawFact)
    assert "future" not in fact.model_dump()["payload"]
    if isinstance(fact.payload, QuestionAskedFactPayload):
        assert fact.payload.options == []
    if isinstance(fact.payload, PauseReported):
        assert fact.payload.by == "operator"
    if isinstance(fact.payload, UsageRecorded):
        assert fact.payload.cost_usd is fact.payload.estimated_cost_usd is None
    for key in payload:
        incomplete = {k: v for k, v in payload.items() if k != key}
        missing = RunnerFactBatch.model_validate({"facts": [{"seq": 1, "kind": kind, "payload": incomplete}]})
        assert isinstance(missing.facts[0], RawFact), key


def test_unknown_fact_keeps_its_payload() -> None:
    raw = RawFact(seq=2, kind="future.kind", payload={"future": ["x"]})
    assert RunnerFactBatch.model_validate({"facts": [raw.model_dump()]}).facts == [raw]


def test_skew_checker_reaches_each_payload_through_the_open_union() -> None:
    app = FastAPI()

    @app.post("/api/fleet/events")
    def push(batch: RunnerFactBatch) -> None: ...

    base = app.openapi()
    schemas = base["components"]["schemas"]
    mapping = schemas["KnownFact"]["discriminator"]["mapping"]
    assert set(mapping) == set(_MINIMAL) == {value for name, value in vars(fact_kinds).items() if name.isupper()}
    for kind, ref in mapping.items():
        model = schemas[ref.split("/")[-1]]["properties"]["payload"]["$ref"].split("/")[-1]
        assert set(schemas[model].get("required", [])) == set(_MINIMAL[kind])
        head = deepcopy(base)
        head["components"]["schemas"][model].setdefault("required", []).append("future")
        assert any(
            v.where == f"{model}.future" and v.reason == "request property became required"
            for v in classify_spec_diff(base, head)
        )


@pytest.mark.parametrize("kind", ["lease.minted", "escalation.recorded", "question.asked", "usage.recorded"])
def test_persisted_fact_integers_fit_both_stores(kind: str) -> None:
    payload = _MINIMAL[kind]
    for key in payload:
        if key != "epoch" and not key.endswith("_tokens"):
            continue
        for value in (-(2**31) - 1, -(2**31), 2**31 - 1, 2**31):
            batch = RunnerFactBatch.model_validate(
                {"facts": [{"seq": 1, "kind": kind, "payload": {**payload, key: value}}]}
            )
            assert isinstance(batch.facts[0], RawFact) == (value < -(2**31) or value >= 2**31), (key, value)


def test_skew_checker_reaches_subscription_window_entries() -> None:
    app = FastAPI()

    @app.post("/api/fleet/events")
    def push(batch: RunnerFactBatch) -> None: ...

    base = app.openapi()
    schemas = base["components"]["schemas"]
    items = schemas["UsageSampled"]["properties"]["windows"]["items"]
    window = items["$ref"].split("/")[-1]
    assert set(schemas[window]["required"]) == {"window", "utilization_pct", "window_seconds", "resets_at"}
    head = deepcopy(base)
    entry = head["components"]["schemas"][window]
    entry["properties"]["account_scope"] = {"type": "string"}
    assert not classify_spec_diff(base, head)
    entry["required"].append("account_scope")
    assert any(
        v.where == f"{window}.account_scope" and v.reason == "request property became required"
        for v in classify_spec_diff(base, head)
    )
