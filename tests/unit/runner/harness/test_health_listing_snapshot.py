from types import SimpleNamespace
from typing import cast

from winter_fleet.runner.api.harness_health import harness_health_list
from winter_fleet.runner.harness.harness_set import HarnessAssemblyKey, HarnessSet, HarnessSets
from winter_fleet.runner.harness.health import HarnessHealthCause, HarnessHealthResult
from winter_fleet.runner.harness.registry import HarnessBinding, HarnessRegistry
from winter_fleet.runner.harness.wiring import current_harnesses


def test_listing_keeps_one_set_when_publication_occurs_during_health_read() -> None:
    key = HarnessAssemblyKey(())
    sets = HarnessSets(lambda _key, _previous: old)

    class Health:
        def __init__(self, version: str, available: bool) -> None:
            self.version = version
            self.available = available

        def get(self, harness_id: str) -> HarnessHealthResult:
            if self.version == "old":
                sets.publish(key, new)
            cause = None if self.available else HarnessHealthCause.MISSING_BINARY
            return HarnessHealthResult(harness_id, self.available, cause, ())

        def displayed_version(self, harness_id: str) -> str:
            return self.version

        def admitted_range(self, harness_id: str) -> str:
            return self.version + "-range"

    registry = HarnessRegistry({"example": HarnessBinding()})
    old = cast(HarnessSet, SimpleNamespace(registry=registry, health=Health("old", False)))
    new = cast(HarnessSet, SimpleNamespace(registry=registry, health=Health("new", True)))
    sets.publish(key, old)

    (item,) = harness_health_list(current_harnesses(sets)).items

    assert sets.current is new
    assert (item.harness_id, item.available, item.cause, item.version, item.admitted_range) == (
        "example",
        False,
        "missing_binary",
        "old",
        "old-range",
    )
