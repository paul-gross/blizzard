"""``GET /api/verbs`` answers every tenant verb — its help and where it can be held — to anyone holding ``fleet:view``,
and no hub-level permission among them (component tier)."""

from __future__ import annotations

from pathlib import Path

from tests.support.scaffolding import build_hub, seed_session, seed_user
from winter_fleet.auth_core import Role
from winter_fleet.hub.auth.permissions import HUB_PERMISSIONS, PROJECT_VERBS, VERB_HELP


def test_a_guest_reads_every_tenant_verb_and_no_hub_level_one(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    guest = seed_user(hub, username="gus", role=Role.GUEST)

    resp = hub.client.get("/api/verbs", headers={"Cookie": f"bz_session={seed_session(hub, guest)}"})

    assert resp.status_code == 200, resp.text
    rows = resp.json()
    assert len(rows) == 19
    assert rows == [
        {"verb": verb.value, "help": text, "held_in": "project" if verb in PROJECT_VERBS else "tenant"}
        for verb, text in VERB_HELP.items()
    ]
    assert {row["verb"] for row in rows}.isdisjoint(p.value for p in HUB_PERMISSIONS)


def test_a_person_without_a_membership_answers_as_no_tenant(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    pending = seed_user(hub, username="pat", role=Role.PENDING)

    resp = hub.client.get("/api/verbs", headers={"Cookie": f"bz_session={seed_session(hub, pending)}"})

    assert resp.status_code == 404, resp.text
