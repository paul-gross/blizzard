"""Exercise the same per-fact decoding as a fleet push."""

from winter_fleet.hub.api.ingest_broadcast import pushed_facts
from winter_fleet.hub.domain.execution.facts import PushedFact
from winter_fleet.wire.facts import RunnerFactBatch


def pushed_fact(seq: int, kind: str, payload: object) -> PushedFact:
    batch = RunnerFactBatch.model_validate({"facts": [{"seq": seq, "kind": kind, "payload": payload}]})
    return pushed_facts(batch)[0]
