"""The census of the verbs a configuration document's changes ask for: every kind of configured record names one, held
where that verb can be held."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from winter_fleet.auth_core import Permission
from winter_fleet.hub.auth.permissions import PROJECT_VERBS, TENANT_ONLY
from winter_fleet.hub.domain.config.changes import RecordKind
from winter_fleet.hub.domain.config_apply.verbs import LANDING_ORDER_VERB, PROMOTING_VERB, VERB_OF, ChangeArea


def _breaches(kinds: Iterable[RecordKind], verbs: Mapping[RecordKind, tuple[Permission, ChangeArea]]) -> list[str]:
    """Each of ``kinds`` naming no verb, and each naming one no grant could hold in the area it names."""
    breaches: list[str] = []
    for kind in kinds:
        if kind not in verbs:
            breaches.append(f"{kind}: no verb")
            continue
        verb, area = verbs[kind]
        if verb not in (TENANT_ONLY if area is ChangeArea.TENANT else PROJECT_VERBS):
            breaches.append(f"{kind}: {verb} cannot be held there")
    return breaches


def test_every_kind_of_record_names_the_verb_its_change_asks_for() -> None:
    assert _breaches(RecordKind, VERB_OF) == []
    assert {LANDING_ORDER_VERB, PROMOTING_VERB} <= PROJECT_VERBS


def test_the_census_fails_a_kind_with_no_verb_and_a_tenant_verb_asked_of_a_project() -> None:
    verbs = {kind: asked for kind, asked in VERB_OF.items() if kind is not RecordKind.SCOPE}
    verbs[RecordKind.ROUTINE] = (Permission.CONFIG_EDIT, ChangeArea.PROJECT)

    assert _breaches(RecordKind, verbs) == ["scope: no verb", "routine: config:edit cannot be held there"]
