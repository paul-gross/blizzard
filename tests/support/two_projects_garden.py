"""The garden rows of a :class:`~tests.support.two_projects_world.TwoProjects`: in each project a routine, its scope, a
cadence keeping it, one escalated run that delivered findings, and proposals open and passed. Both projects land in
one repository name, and each one's exited finding is superseded by the other's, the two places a row of one project
meets the other's."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlencode

from sqlalchemy import insert, update

from tests.support.scaffolding import stamp
from tests.support.two_projects_world import RUNNER_NAME, ProjectRows, TwoProjects, ok
from winter_fleet.foundation.ids import Id
from winter_fleet.hub.store import schema as s

#: The repository name both projects' chunks land in.
SHARED_REPO = "shared-code"
TAKEOVER = f"ssh {RUNNER_NAME} resume"
#: A span around the harness clock, which a garden's runs, proposals and facts fall inside.
SPAN = {"since": "2026-01-01T00:00:00Z", "until": "2026-12-31T00:00:00Z"}
#: The deprecated views naming no project, which refuse a caller who views several.
CALL_PROJECT_ALIASES = frozenset({"/api/scopes/{slug}", "/api/scopes/{slug}/routines"})


@dataclass(frozen=True)
class GardenRows:
    """One project's garden rows, each by the id its routes name it by."""

    routine: str
    routine_slug: str
    scope: str
    cadence: str
    #: The routine run's chunk, and the set it delivered.
    run: str
    finding_set: str
    #: A live finding, and one superseded by the other project's live finding.
    finding: str
    superseded: str
    proposal: str
    passed: str

    @property
    def markers(self) -> frozenset[str]:
        return frozenset(vars(self).values())


@dataclass(frozen=True)
class Garden:
    winter: GardenRows
    blizzard: GardenRows


def garden_paths(path: str, project: ProjectRows, rows: GardenRows) -> list[str]:
    """The garden view ``path`` naming each of ``rows``' records it can, with the query it needs to answer them; empty
    for any other route."""
    span = urlencode(SPAN)
    trend = {"project": project.slug, "routine": rows.routine_slug, "introduced_boundary": SPAN["since"]}
    fixed = {
        "/api/cadences": ["", "?include_retired=true"],
        "/api/findings": ["", "?include_gone=true", f"?routine={rows.routine_slug}&project={project.slug}"],
        "/api/findings/classes": [""],
        "/api/garden-proposals": [""],
        "/api/routines": ["", "?include_retired=true"],
        "/api/routines/proposal-counts": [f"?{span}"],
        "/api/routines/trend": [f"?{urlencode(trend)}&{span}"],
        "/api/runs": [f"?{span}"],
        "/api/scopes": [""],
        "/api/cadences/{cadence_id}": [""],
        "/api/cadences/{cadence_id}/errands": [""],
        "/api/findings/{finding_id}": [""],
        "/api/garden-proposals/{proposal_id}": [""],
        "/api/routines/{routine_id}": [""],
        "/api/routines/{routine_id}/baselines": [""],
        "/api/routines/{routine_id}/scopes": [""],
        "/api/routines/{routine_id}/sweeps": [f"?{span}"],
        "/api/runs/{chunk_id}": [""],
        "/api/scopes/{slug}": [""],
        "/api/scopes/{slug}/routines": [""],
    }
    named = {"project": project.project, "routine_id": rows.routine, "cadence_id": rows.cadence, "slug": rows.scope}
    named |= {"chunk_id": rows.run, "finding_id": rows.finding, "proposal_id": rows.proposal}
    settled = {**named, "finding_id": rows.superseded, "proposal_id": rows.passed}
    queries = fixed.get(path.replace("/projects/{project}", ""), [])
    return list(dict.fromkeys(path.format(**each) + query for each in (named, settled) for query in queries))


def seed_garden(world: TwoProjects) -> Garden:
    rows = {each.slug: _garden(world, each) for each in (world.winter, world.blizzard)}
    for label, other in (("winter", "blizzard"), ("blizzard", "winter")):
        body = {"finding_ids": [rows[label].superseded], "superseded_by": rows[other].finding, "note": "same defect"}
        ok(world.hub.client.post("/api/findings/supersede", json=body, headers=world.admin))
    return Garden(rows["winter"], rows["blizzard"])


def _garden(world: TwoProjects, project: ProjectRows) -> GardenRows:
    client, admin, label = world.hub.client, world.admin, project.slug
    base = f"/api/projects/{project.project}"
    routine_slug, scope = f"{label}-sweep", f"{label}-scope"
    body = {"slug": routine_slug, "name": routine_slug, "graph_name": "marked", "default_scope_slug": scope}
    routine = ok(client.post(f"{base}/routines", json=body, headers=admin), 201)["routine_id"]
    chore = {"key": f"{label}-chore", "routine": routine_slug, "scopes": "all", "mode": "full"}
    kept = {"slug": f"{label}-cadence", "spacing": "1h", "chores": [chore]}
    cadence = ok(client.post(f"{base}/cadences", json=kept, headers=admin), 201)
    run = ok(client.post(f"/api/routines/{routine}/run", json={}, headers=admin), 201)
    rows = GardenRows(
        routine=routine,
        routine_slug=routine_slug,
        scope=scope,
        cadence=cadence["cadence_id"],
        run=run["chunk_id"],
        finding_set=Id.mint_at("fins", world.hub.clock.now()).value,
        finding=f"fin_{label}_live",
        superseded=f"fin_{label}_superseded",
        proposal="",
        passed="",
    )
    ok(client.post(f"/api/chunks/{rows.run}/promote", headers=admin), 202)
    _deliver(world, project, rows, work_ref=run["ref"], cadence=rows.cadence, chore=cadence["chores"][0]["chore_id"])
    proposals: list[str] = []
    for title in ("open", "passed"):
        filed = {
            "routine": routine_slug,
            "class": f"{label}-class",
            "title": f"{label} {title}",
            "body": "b",
            "findings": [rows.finding],
        }
        created = ok(client.post(f"{base}/garden-proposals", json=filed, headers=admin), 201)
        proposals.append(created["proposal_id"])
    ok(client.post(f"/api/garden-proposals/{proposals[1]}/pass", json={"reason": f"{label} no"}, headers=admin))
    return GardenRows(**{**vars(rows), "proposal": proposals[0], "passed": proposals[1]})


def _deliver(
    world: TwoProjects, project: ProjectRows, rows: GardenRows, *, work_ref: str, cadence: str, chore: str
) -> None:
    """What the run left: its cadence's mark, an open escalation, a landing after its delivery, and one finding set
    adding both findings and observing the live one."""
    now, label, scope = world.hub.clock.now(), project.slug, rows.scope
    keyed = {"tenant_id": world.hub.tenant, "project_id": project.project}
    tenant = {"tenant_id": world.hub.tenant}
    revisions = json.dumps({SHARED_REPO: "aaa"})
    ops = [
        *({"op": "add", "class": f"{label}-class", "locus": f"{label}.py", "summary": label} for _ in range(2)),
        {"op": "observed", "id": rows.finding},
    ]
    delta = {"scope": scope, "revisions": {SHARED_REPO: "aaa"}, "measurement": f"{label} 3", "findings": ops}
    with world.hub.engine.begin() as conn:
        items = s.work_items.c
        item = conn.execute(
            s.work_items.select()
            .with_only_columns(items.work_item_id)
            .where(items.tenant_id == world.hub.tenant, items.source == "hub", items.ref == work_ref)
        ).scalar_one()
        marks = s.work_item_runs.c
        conn.execute(
            update(s.work_item_runs)
            .where(marks.tenant_id == world.hub.tenant, marks.work_item_id == item)
            .values(cadence_id=cadence, chore_id=chore)
        )
        conn.execute(
            insert(s.escalations).values(
                stamp(
                    s.escalations,
                    **tenant,
                    chunk_id=rows.run,
                    epoch=1,
                    takeover_command=TAKEOVER,
                    wrapped_takeover_command=f"{TAKEOVER} --wrapped",
                    recorded_at=now,
                )
            )
        )
        conn.execute(
            insert(s.artifacts).values(
                stamp(
                    s.artifacts,
                    **tenant,
                    artifact_id=f"art_{label}",
                    chunk_id=rows.run,
                    node_id="nd_1",
                    node_name="deliver",
                    epoch=1,
                    name="findings",
                    kind="asset",
                    data=json.dumps(delta),
                    produced_at=now,
                    seq=1,
                )
            )
        )
        conn.execute(
            insert(s.finding_sets).values(
                stamp(
                    s.finding_sets,
                    **keyed,
                    finding_set_id=rows.finding_set,
                    artifact_id=f"art_{label}",
                    chunk_id=rows.run,
                    scope_slug=scope,
                    routine_name=rows.routine_slug,
                    revisions=revisions,
                    measurement=f"{label} 3",
                )
            )
        )
        for finding in (rows.finding, rows.superseded):
            values = {"class_": f"{label}-class", "locus": f"{label}.py", "summary": label, "source": "routine"}
            conn.execute(
                insert(s.findings).values(
                    stamp(
                        s.findings,
                        **keyed,
                        finding_id=finding,
                        scope_slug=scope,
                        routine_name=rows.routine_slug,
                        **values,
                    )
                )
            )
            fact = {"finding_id": finding, "kind": "add", "recorded_at": now, "finding_set_id": rows.finding_set}
            conn.execute(insert(s.finding_facts).values(stamp(s.finding_facts, **tenant, **fact)))
        landed = {"chunk_id": rows.run, "repo": SHARED_REPO, "commit_hash": "bbb"}
        conn.execute(
            insert(s.delivery_repo_landed).values(
                stamp(s.delivery_repo_landed, **tenant, **landed, landed_at=now + timedelta(minutes=1))
            )
        )
