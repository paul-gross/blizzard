"""The seed plan: which keys a file may still seed, and the entries it would make."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from winter_fleet.foundation.config_keys import INTEGER, ConfigKey, ConfigRegistry, ConfigView, Lifetime
from winter_fleet.foundation.settings_record.vocabulary import Entry
from winter_fleet.runner.settings.seed import SeedPlan, plan_seed

_REGISTRY = ConfigRegistry(
    "demo",
    (
        ConfigKey("a", INTEGER, lifetime=Lifetime.BOOT),
        ConfigKey("b", INTEGER, lifetime=Lifetime.BOOT),
        ConfigKey("c", INTEGER, lifetime=Lifetime.BOOT),
    ),
)


def _file(document: Mapping[str, object]) -> ConfigView:
    return ConfigView.root(_REGISTRY, document, strict=True)


@pytest.mark.parametrize("held", ["a", "b"], ids=["alias-held", "replacement-held"])
@pytest.mark.parametrize("entry", [Entry(5), Entry(None, at_default=True)], ids=["value", "tombstone"])
def test_a_plan_blocks_both_spellings_once_either_has_an_entry(held: str, entry: Entry) -> None:
    plan = plan_seed({held: entry}, ("a", "b", "c"), _file({"a": 1, "b": 2, "c": 3}), {"a": "b"})
    assert plan == SeedPlan((held, "c"), {"c": Entry(3)})


def test_a_plan_without_a_held_alias_keeps_both_spellings() -> None:
    plan = plan_seed({}, ("a", "b"), _file({"a": 1, "b": 2}), {"a": "b"})
    assert plan.keys == ("a", "b")


def test_a_plan_keeps_every_open_key_and_pends_the_whole_resulting_seed() -> None:
    plan = plan_seed({"a": Entry(None, at_default=True)}, ("a", "b", "c"), _file({"a": 9, "c": 4}))
    assert plan == SeedPlan(("a", "b", "c"), {"c": Entry(4)})
