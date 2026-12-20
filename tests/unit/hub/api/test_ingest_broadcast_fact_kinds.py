"""Every runner fact kind the kernel declares is classified for the ingest broadcast exactly once —
runner-scoped (published by its own arm) or chunk-scoped (routed by its payload's ``chunk_id``)."""

from __future__ import annotations

import pytest

from winter_fleet.foundation import fact_kinds
from winter_fleet.hub.api.ingest_broadcast import CHUNK_SCOPED_FACT_KINDS, RUNNER_ARM_BY_FACT_KIND, IngestBroadcast
from winter_fleet.wire.facts import RunnerFact, RunnerFactBatch


def _declared_fact_kinds() -> set[str]:
    return {
        value
        for name, value in vars(fact_kinds).items()
        if name.isupper() and isinstance(value, str) and "." in value and not name.startswith("_")
    }


def test_every_declared_fact_kind_is_runner_scoped_or_chunk_scoped_never_both() -> None:
    runner_scoped = set(RUNNER_ARM_BY_FACT_KIND)

    assert runner_scoped & CHUNK_SCOPED_FACT_KINDS == set()
    assert runner_scoped | CHUNK_SCOPED_FACT_KINDS == _declared_fact_kinds()


@pytest.mark.parametrize("kind", sorted(RUNNER_ARM_BY_FACT_KIND))
def test_a_runner_scoped_kind_never_reaches_the_chunk_arm(kind: str) -> None:
    fact = _fact(kind, "ch_1")

    assert IngestBroadcast.chunk_arm_id(fact) is None


@pytest.mark.parametrize("kind", sorted(CHUNK_SCOPED_FACT_KINDS))
def test_a_chunk_scoped_kind_reaches_the_chunk_arm_on_its_chunk_id(kind: str) -> None:
    assert IngestBroadcast.chunk_arm_id(_fact(kind, "ch_1")) == "ch_1"
    assert IngestBroadcast.chunk_arm_id(_fact(kind, None)) is None


def _fact(kind: str, chunk_id: str | None) -> RunnerFact:
    payload = {
        "chunk_id": chunk_id,
        "epoch": 1,
        "question_id": "q",
        "question": "?",
        "node_id": "n",
        "kind": "k",
        "model": "m",
        "severity": "warning",
        "input_tokens": 1,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_create_tokens": 0,
    }
    return RunnerFactBatch.model_validate({"facts": [{"seq": 1, "kind": kind, "payload": payload}]}).facts[0]
