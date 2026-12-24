"""Packaged-graph reconciliation — mint only what changed.

Graphs live in the store, not on disk, so shipping a changed graph in a new wheel used to
change nothing. Drives the real reconciler over a fixture "packaged set" — mint iff the
inlined definition differs. One case uses the real set: reconciling the wheel twice is a no-op.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import sqlalchemy as sa
import yaml
from structlog.contextvars import merge_contextvars
from structlog.testing import capture_logs
from typing_extensions import TypeIs

from tests.support.scaffolding import HubHarness, build_hub, default_tenant, hub_scoped
from winter_fleet.hub.documents import YAML_CODEC
from winter_fleet.hub.domain.graph.authoring import GraphMintService
from winter_fleet.hub.domain.graph.lifecycle import GraphLifecycleService
from winter_fleet.hub.domain.graph.model import GraphArtifact, GraphDoc, IReadGraphRepository
from winter_fleet.hub.graph_sync import GraphReconciliation, GraphSyncOutcome, GraphSyncStatus, reconcile_open_tenants
from winter_fleet.hub.graphs import PACKAGED, PackagedGraphs
from winter_fleet.hub.store import schema as s

_GRAPH_YAML = """
name: {name}
entry: build
nodes:
  build:
    executor: runner
    prompt: ./prompts/build.md
    judgement:
      prompt: judge it
      choices:
        pass:
          description: it works
          to: done
    retries:
      max: 1
      exhausted: escalate
"""


def _packaged(tmp_path: Path, name: str, *, prompt: str = "do the work", body: str | None = None) -> Path:
    """Write one packaged-graph directory — ``graph.yaml`` plus its own ``prompts/``."""
    directory = tmp_path / "graphs" / name
    (directory / "prompts").mkdir(parents=True, exist_ok=True)
    (directory / "prompts" / "build.md").write_text(prompt)
    graph_yaml = directory / "graph.yaml"
    graph_yaml.write_text(body if body is not None else _GRAPH_YAML.format(name=name))
    return graph_yaml


def _written(tmp_path: Path) -> PackagedGraphs:
    """The fixture packaged set every :func:`_packaged` call writes into."""
    return PackagedGraphs(tmp_path / "graphs")


def _sync(hub: HubHarness, packaged: PackagedGraphs) -> list[GraphSyncOutcome]:
    return GraphReconciliation(
        hub.default_adapter(GraphMintService), hub.default_adapter(IReadGraphRepository), YAML_CODEC, packaged
    ).outcomes()


def _statuses(outcomes: list[GraphSyncOutcome]) -> list[tuple[str, str]]:
    return [(o.name, o.status.value) for o in outcomes]


def test_a_graph_with_no_lineage_mints_as_the_first_of_its_name(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _packaged(tmp_path, "fresh")

    outcomes = _sync(hub, _written(tmp_path))

    assert _statuses(outcomes) == [("fresh", "minted")]
    assert outcomes[0].graph_id is not None
    assert outcomes[0].detail == "first of its name"
    listed = hub.client.get("/api/graphs").json()
    assert [(g["name"], g["effective"]) for g in listed] == [("fresh", True)]


def test_reconciling_twice_mints_nothing_the_second_time(tmp_path: Path) -> None:
    # Idempotence is what makes this safe to run at the end of *every* deploy: a wheel
    # that changed no graph must not supersede a definition or churn its lineage.
    hub = build_hub(tmp_path)
    _packaged(tmp_path, "steady")

    first = _sync(hub, _written(tmp_path))
    second = _sync(hub, _written(tmp_path))

    assert _statuses(first) == [("steady", "minted")]
    assert _statuses(second) == [("steady", "up-to-date")]
    assert second[0].graph_id is None
    assert len(hub.client.get("/api/graphs").json()) == 1  # one mint, not two


def test_a_prompt_only_edit_is_detected_and_minted(tmp_path: Path) -> None:
    # The case a `graph.yaml` diff misses: `mint` inlines every prompt file reference, so
    # editing `prompts/build.md` changes the minted graph while `graph.yaml` stays identical.
    hub = build_hub(tmp_path)
    path = _packaged(tmp_path, "prompted", prompt="do the work")
    first = _sync(hub, _written(tmp_path))[0]
    before = path.read_text()

    hub.clock.advance(timedelta(minutes=1))  # distinct created_at → a deterministic newest
    (path.parent / "prompts" / "build.md").write_text("do the work, but carefully")
    outcomes = _sync(hub, _written(tmp_path))

    assert path.read_text() == before  # graph.yaml untouched
    assert _statuses(outcomes) == [("prompted", "minted")]
    assert outcomes[0].detail == "packaged definition differs from the newest mint"
    # The new mint is effective and supersedes the prior one; both are retained.
    listed = {g["graph_id"]: g for g in hub.client.get("/api/graphs").json()}
    assert listed[outcomes[0].graph_id]["effective"] is True
    assert listed[first.graph_id]["effective"] is False
    shown = hub.client.get(f"/api/graphs/{outcomes[0].graph_id}").json()
    assert shown["nodes"][0]["prompt"] == "do the work, but carefully"


def test_a_changed_mark_mints_and_an_unchanged_one_does_not(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    path = _packaged(tmp_path, "marked", body=f"{_GRAPH_YAML.format(name='marked')}\nicon: ./mark.png\n")
    icon = path.parent / "mark.png"
    icon.write_bytes(b"\x89PNG\r\n\x1a\nold")

    first, unchanged = _sync(hub, _written(tmp_path)), _sync(hub, _written(tmp_path))
    hub.clock.advance(timedelta(minutes=1))
    icon.write_bytes(b"\x89PNG\r\n\x1a\nnew")
    changed = _sync(hub, _written(tmp_path))

    assert [_statuses(run) for run in (first, unchanged, changed)] == [
        [("marked", "minted")],
        [("marked", "up-to-date")],
        [("marked", "minted")],
    ]
    digests = {g["graph_id"]: g["mark"]["icon_digest"] for g in hub.client.get("/api/graphs").json()}
    assert digests[first[0].graph_id] != digests[changed[0].graph_id]


def test_a_packaged_graph_with_a_refused_mark_is_a_failed_row(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _packaged(tmp_path, "worded", body=f"{_GRAPH_YAML.format(name='worded')}\nemoji: hi\n")

    (outcome,) = _sync(hub, _written(tmp_path))

    assert outcome.status is GraphSyncStatus.FAILED
    assert outcome.detail == "graph: `emoji` must not carry a letter, got 'hi'"


def test_reformatting_the_yaml_is_not_a_change(tmp_path: Path) -> None:
    # The comparison is over the parsed, inlined definition — not bytes — so quoting,
    # block style and key order do not churn the lineage.
    hub = build_hub(tmp_path)
    path = _packaged(tmp_path, "tidy")
    _sync(hub, _written(tmp_path))
    reformatted = yaml.safe_dump(yaml.safe_load(path.read_text()), sort_keys=True, default_flow_style=True)
    path.write_text(reformatted)

    outcomes = _sync(hub, _written(tmp_path))

    assert _statuses(outcomes) == [("tidy", "up-to-date")]


# One declared artifact file, its entry name deliberately unlike its filename: an error
# message carrying only one of the two can then never satisfy an assertion for the other.
_ARTIFACT_GRAPH_YAML = """
name: {name}
artifacts:
  docket: ./reference-notes.md
entry: build
nodes:
  build:
    executor: runner
    prompt: ./prompts/build.md
    judgement:
      prompt: judge it
      choices:
        pass:
          description: it works
          to: done
"""

# Multi-line, blank-line-bearing, newline-terminated — the shape a real declared file has,
# which the mint must bake byte-identically rather than reflow.
_DOCKET_TEXT = "# Docket\n\n- one term: what it means\n- another term\n\n  a continuation line\n"


def _docketed(tmp_path: Path, name: str, *, docket: str | None = _DOCKET_TEXT) -> Path:
    """One packaged-graph directory declaring `artifacts:`; ``docket=None`` leaves the
    declared file absent."""
    graph_yaml = _packaged(tmp_path, name, body=_ARTIFACT_GRAPH_YAML.format(name=name))
    if docket is not None:
        (graph_yaml.parent / "reference-notes.md").write_text(docket)
    return graph_yaml


def test_a_declared_artifact_file_mints_with_its_own_text_baked(tmp_path: Path) -> None:
    # The file-minted half of the declaration: reconciliation inlines `artifacts:` at load
    # and bakes each entry's file text into the mint verbatim, multi-line content included.
    hub = build_hub(tmp_path)
    _docketed(tmp_path, "docketed")

    outcomes = _sync(hub, _written(tmp_path))

    assert _statuses(outcomes) == [("docketed", "minted")]
    graph_id = outcomes[0].graph_id
    assert graph_id is not None
    minted = hub.default_adapter(IReadGraphRepository).get(graph_id)
    assert minted is not None
    assert minted.artifacts == [GraphArtifact(name="docket", content=_DOCKET_TEXT, ordinal=0)]


def test_an_artifact_only_edit_is_detected_and_minted(tmp_path: Path) -> None:
    # The same case a prompt-only edit makes: `graph.yaml` stays byte-identical while the
    # baked content changed, so only the comparison over the parsed definition sees it.
    hub = build_hub(tmp_path)
    graph_yaml = _docketed(tmp_path, "docketed")
    _sync(hub, _written(tmp_path))
    before = graph_yaml.read_text()

    hub.clock.advance(timedelta(minutes=1))  # distinct created_at → a deterministic newest
    (graph_yaml.parent / "reference-notes.md").write_text("# Docket\n\n- a revised term\n")
    outcomes = _sync(hub, _written(tmp_path))

    assert graph_yaml.read_text() == before  # graph.yaml untouched
    assert _statuses(outcomes) == [("docketed", "minted")]
    graph_id = outcomes[0].graph_id
    assert graph_id is not None
    minted = hub.default_adapter(IReadGraphRepository).get(graph_id)
    assert minted is not None
    assert [a.content for a in minted.artifacts] == ["# Docket\n\n- a revised term\n"]


def test_a_graph_declaring_a_missing_artifact_file_is_reported_failed(tmp_path: Path) -> None:
    # A missing `artifacts:` file is a load-time error, so it surfaces here exactly
    # like an unparseable graph.yaml — as a per-graph `failed` row naming the entry.
    hub = build_hub(tmp_path)
    graph_yaml = _docketed(tmp_path, "missing-artifact", docket=None)

    outcomes = _sync(hub, _written(tmp_path))

    assert _statuses(outcomes) == [("missing-artifact", "failed")]
    assert outcomes[0].detail is not None
    assert "docket" in outcomes[0].detail
    assert str(graph_yaml.parent / "reference-notes.md") in outcomes[0].detail


def test_a_failing_graph_does_not_stop_the_others_and_is_reported(tmp_path: Path) -> None:
    # A wheel shipping one bad graph must still converge the rest and say which one it
    # could not — the report is per graph, and only the bad row is `failed`.
    hub = build_hub(tmp_path)
    _packaged(tmp_path, "aaa-good")
    _packaged(tmp_path, "bbb-invalid", body="name: bbb-invalid\nentry: nowhere\nnodes: {}\n")
    _packaged(tmp_path, "ccc-unparseable", body="name: ccc\nnodes: [oops\n")
    _packaged(tmp_path, "ddd-good")

    outcomes = _sync(hub, _written(tmp_path))

    assert _statuses(outcomes) == [
        ("aaa-good", "minted"),
        ("bbb-invalid", "failed"),
        ("ccc-unparseable", "failed"),
        ("ddd-good", "minted"),
    ]
    assert outcomes[1].detail  # the validator's errors, not an empty string
    assert outcomes[2].name == "ccc-unparseable"  # named by its directory: it has no parsed name
    assert {g["name"] for g in hub.client.get("/api/graphs").json()} == {"aaa-good", "ddd-good"}


def test_an_in_flight_chunk_stays_on_the_definition_it_started_under(tmp_path: Path) -> None:
    # Reconciliation is additive: it supersedes a definition for *future* resolution and
    # never re-pins running work. Deliberate migration is #124/#164's, not this.
    hub = build_hub(tmp_path)
    path = _packaged(tmp_path, "inflight")
    minted = _sync(hub, _written(tmp_path))[0]
    pinned_graph_id = minted.graph_id

    chunk_id = hub.client.post("/api/chunks", json={"tokens": ["default:1"]}).json()["chunk_id"]
    assert hub.client.patch(f"/api/chunks/{chunk_id}", json={"graph_id": pinned_graph_id}).status_code == 202
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["graph_id"] == pinned_graph_id

    hub.clock.advance(timedelta(minutes=1))
    (path.parent / "prompts" / "build.md").write_text("a whole new instruction")
    resynced = _sync(hub, _written(tmp_path))

    assert resynced[0].status is GraphSyncStatus.MINTED
    assert resynced[0].graph_id != pinned_graph_id
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["graph_id"] == pinned_graph_id


def test_the_shipped_packaged_set_reconciles_and_then_reports_up_to_date(tmp_path: Path) -> None:
    """The real wheel, twice — the property a deploy leans on, and the guard that every
    shipped graph validates rather than failing at the operator's deploy."""
    hub = build_hub(tmp_path)
    paths = PACKAGED.paths
    assert paths, "the wheel ships at least one packaged graph"

    first = GraphReconciliation(
        hub.default_adapter(GraphMintService), hub.default_adapter(IReadGraphRepository), YAML_CODEC, PACKAGED
    ).outcomes()
    second = GraphReconciliation(
        hub.default_adapter(GraphMintService), hub.default_adapter(IReadGraphRepository), YAML_CODEC, PACKAGED
    ).outcomes()

    assert {o.status for o in first} == {GraphSyncStatus.MINTED}
    assert {o.status for o in second} == {GraphSyncStatus.UP_TO_DATE}


def test_sync_route_reports_every_graph_and_flags_ok(tmp_path: Path) -> None:
    # The route over the real packaged set — the deploy verb's own surface.
    hub = build_hub(tmp_path)

    first = hub.client.post("/api/graphs/sync", json={})
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["ok"] is True
    assert {e["status"] for e in body["entries"]} == {"minted"}
    assert all(e["graph_id"] for e in body["entries"])

    second = hub.client.post("/api/graphs/sync", json={}).json()
    assert second["ok"] is True
    assert {e["status"] for e in second["entries"]} == {"up-to-date"}
    assert {e["name"] for e in second["entries"]} == {e["name"] for e in body["entries"]}


def test_sync_is_not_swallowed_by_the_graph_id_route(tmp_path: Path) -> None:
    """``/graphs/sync`` must not resolve as ``/graphs/{graph_id}`` with id ``sync``."""
    hub = build_hub(tmp_path)
    assert hub.client.get("/api/graphs/sync").status_code == 404  # no such graph id, by GET
    assert hub.client.post("/api/graphs/sync", json={}).status_code == 200  # the verb, by POST


def test_strict_decode_equals_pyyaml_for_every_packaged_graph() -> None:
    for graph in PACKAGED.files:
        assert YAML_CODEC.decode(graph.path.read_bytes()) == yaml.safe_load(graph.text), graph.path
        assert GraphDoc.of(YAML_CODEC.decode(graph.inlined_yaml(YAML_CODEC).encode())) == graph.doc, graph.path


def test_a_store_seeded_by_the_previous_encoder_reconciles_up_to_date(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    for graph in PACKAGED.files:
        hub.default_adapter(GraphMintService).mint(
            graph.doc, definition_yaml=yaml.safe_dump(graph.body, sort_keys=False)
        )

    outcomes = GraphReconciliation(
        hub.default_adapter(GraphMintService), hub.default_adapter(IReadGraphRepository), YAML_CODEC, PACKAGED
    ).outcomes()

    assert {o.status for o in outcomes} == {GraphSyncStatus.UP_TO_DATE}


_TWO_ARTIFACTS_YAML = """
name: {name}
artifacts:
{declared}
entry: build
nodes:
  build:
    executor: runner
    prompt: ./prompts/build.md
    judgement:
      prompt: judge it
      choices:
        pass:
          description: it works
          to: done
"""


def test_reordering_the_artifacts_map_alone_mints_nothing(tmp_path: Path) -> None:
    # `artifacts:` is a map: its authored order carries no meaning, so a reorder is no
    # change and must not supersede a definition on every deploy.
    hub = build_hub(tmp_path)
    graph_yaml = _packaged(tmp_path, "ordered", body="")
    (graph_yaml.parent / "alpha.md").write_text("alpha text\n")
    (graph_yaml.parent / "beta.md").write_text("beta text\n")
    graph_yaml.write_text(_TWO_ARTIFACTS_YAML.format(name="ordered", declared="  alpha: ./alpha.md\n  beta: ./beta.md"))
    assert _statuses(_sync(hub, _written(tmp_path))) == [("ordered", "minted")]

    graph_yaml.write_text(_TWO_ARTIFACTS_YAML.format(name="ordered", declared="  beta: ./beta.md\n  alpha: ./alpha.md"))
    outcomes = _sync(hub, _written(tmp_path))

    assert _statuses(outcomes) == [("ordered", "up-to-date")]
    assert len(hub.client.get("/api/graphs").json()) == 1


_GARDEN_DELIVER_YAML = """
name: delivering
entry: deliver
nodes:
  deliver:
    executor: hub
    action: garden-deliver
    with: {{delta: {delta}, proposals: docket}}
    judgement:
      choices:
        recorded:
          description: recorded
          to: done
        invalid:
          description: delta fault
          to: deliver
        invalid-proposals:
          description: docket fault
          to: deliver
        failure:
          description: delivery failed
          to: deliver
"""


def test_a_changed_action_argument_alone_is_minted(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    path = _packaged(tmp_path, "delivering", body=_GARDEN_DELIVER_YAML.format(delta="delta"))
    assert _statuses(_sync(hub, _written(tmp_path))) == [("delivering", "minted")]
    assert _statuses(_sync(hub, _written(tmp_path))) == [("delivering", "up-to-date")]

    hub.clock.advance(timedelta(minutes=1))
    path.write_text(_GARDEN_DELIVER_YAML.format(delta="other"))

    assert _statuses(_sync(hub, _written(tmp_path))) == [("delivering", "minted")]


def test_a_stored_run_whose_flag_differs_from_the_packaged_argument_is_minted(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    path = _packaged(tmp_path, "delivering", body=_GARDEN_DELIVER_YAML.format(delta="other"))
    body = yaml.safe_load(path.read_text())
    node = body["nodes"]["deliver"]
    del node["action"], node["with"]
    node["run"] = [
        {"command": "python3 -m blizzard.hub.graphs.scripts.garden_deliver --delta other --proposals docket"}
    ]
    hub.default_adapter(GraphMintService).mint(
        GraphDoc.of(YAML_CODEC.decode(path.read_bytes())), definition_yaml=yaml.safe_dump(body, sort_keys=False)
    )
    # The stored `run:` translates: only the argument below can account for a mint.
    assert _statuses(_sync(hub, _written(tmp_path))) == [("delivering", "up-to-date")]

    hub.clock.advance(timedelta(minutes=1))
    path.write_text(_GARDEN_DELIVER_YAML.format(delta="delta"))

    assert _statuses(_sync(hub, _written(tmp_path))) == [("delivering", "minted")]


def _retire_all(hub: HubHarness, name: str) -> None:
    for summary in hub.default_adapter(IReadGraphRepository).list_summaries():
        if summary.name == name:
            graph = hub.default_adapter(IReadGraphRepository).get(summary.graph_id)
            assert graph is not None
            hub.resolve(default_tenant(hub.engine), GraphLifecycleService).retire(graph, by="operator")


def test_reconciling_a_fully_retired_name_with_an_unchanged_definition_mints_nothing(tmp_path: Path) -> None:
    # Retirement is the operator's brake: a deploy whose packaged definition is unchanged
    # must not silently undo it by minting a fresh enabled graph.
    hub = build_hub(tmp_path)
    _packaged(tmp_path, "braked")
    _sync(hub, _written(tmp_path))
    _retire_all(hub, "braked")

    outcomes = _sync(hub, _written(tmp_path))

    assert _statuses(outcomes) == [("braked", "up-to-date")]
    rows = hub.client.get("/api/graphs").json()
    assert len(rows) == 1
    assert rows[0]["retired"] is True
    assert hub.default_adapter(IReadGraphRepository).get_enabled_by_name("braked") is None


def test_reconciling_a_fully_retired_name_with_a_changed_definition_mints_a_new_enabled_graph(
    tmp_path: Path,
) -> None:
    # A changed definition is a new graph, whatever the retired lineage behind it.
    hub = build_hub(tmp_path)
    path = _packaged(tmp_path, "braked", prompt="do the work")
    first = _sync(hub, _written(tmp_path))[0]
    _retire_all(hub, "braked")

    hub.clock.advance(timedelta(minutes=1))
    (path.parent / "prompts" / "build.md").write_text("do the work, differently")
    outcomes = _sync(hub, _written(tmp_path))

    assert _statuses(outcomes) == [("braked", "minted")]
    new_id = outcomes[0].graph_id
    assert new_id is not None and new_id != first.graph_id
    enabled = hub.default_adapter(IReadGraphRepository).get_enabled_by_name("braked")
    assert enabled is not None and enabled.graph_id == new_id
    listed = {g["graph_id"]: g for g in hub.client.get("/api/graphs").json()}
    assert listed[new_id]["retired"] is False
    assert listed[first.graph_id]["retired"] is True


def _seed_unreadable(hub: HubHarness, path: Path) -> str:
    """Mint ``path``'s graph beside a stored definition the parser rejects."""
    doc = GraphDoc.of(YAML_CODEC.decode(path.read_bytes()))
    body = yaml.safe_load(path.read_text())
    body["nodes"]["build"]["produces"] = [{"name": "out", "kind": "not-a-kind"}]
    minted, _ = hub.default_adapter(GraphMintService).mint(doc, definition_yaml=yaml.safe_dump(body))
    return minted.graph_id


def test_reconciling_a_fully_retired_name_whose_stored_definition_no_longer_parses_holds(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    path = _packaged(tmp_path, "braked")
    seeded = _seed_unreadable(hub, path)
    _retire_all(hub, "braked")

    outcomes = _sync(hub, _written(tmp_path))

    assert _statuses(outcomes) == [("braked", "failed")]
    assert outcomes[0].graph_id is None
    assert outcomes[0].detail is not None
    assert "no longer parses" in outcomes[0].detail
    assert "winter hub graph enable" in outcomes[0].detail
    assert [g["graph_id"] for g in hub.client.get("/api/graphs").json()] == [seeded]
    assert hub.default_adapter(IReadGraphRepository).get_enabled_by_name("braked") is None


def test_the_hold_warning_names_the_tenant_a_cross_tenant_pass_was_reconciling(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    path = _packaged(tmp_path, "braked")
    _seed_unreadable(hub, path)
    _retire_all(hub, "braked")
    tenant = default_tenant(hub.engine)
    reconciliation = GraphReconciliation(
        hub.default_adapter(GraphMintService), hub.default_adapter(IReadGraphRepository), YAML_CODEC, _written(tmp_path)
    )

    with capture_logs(processors=[merge_contextvars]) as logs:
        reconcile_open_tenants({tenant: "default"}, lambda _: reconciliation)

    held = [e for e in logs if e["event"] == "retired graph held: its stored definition no longer parses"]
    assert [e["tenant_id"] for e in held] == [tenant]


def test_reconciling_an_enabled_name_whose_stored_definition_no_longer_parses_mints(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    path = _packaged(tmp_path, "unreadable")
    seeded = _seed_unreadable(hub, path)
    hub.clock.advance(timedelta(minutes=1))

    outcomes = _sync(hub, _written(tmp_path))

    assert _statuses(outcomes) == [("unreadable", "minted")]
    assert outcomes[0].graph_id != seeded


def test_a_retire_landing_after_the_unlocked_read_is_not_lifted_by_the_mint(tmp_path: Path) -> None:
    """The mint decision is made again under the name lock: a retire that lands between reconciliation's first
    read of the name's enabled mint and its mint leaves the name held, not freshly minted."""
    hub = build_hub(tmp_path)
    path = _packaged(tmp_path, "raced")
    seeded = _seed_unreadable(hub, path)
    hub.clock.advance(timedelta(minutes=1))
    store: Any = hub.default_adapter(GraphMintService).graphs
    real = store.graph_id_of_enabled_name

    def _retiring_after_the_read(name: str, *, transaction: Any = None) -> str | None:
        answer = real(name, transaction=transaction)
        if transaction is None:
            store.graph_id_of_enabled_name = real
            _retire_all(hub, name)
        return answer

    store.graph_id_of_enabled_name = _retiring_after_the_read

    outcomes = _sync(hub, _written(tmp_path))

    assert _statuses(outcomes) == [("raced", "failed")]
    assert outcomes[0].graph_id is None
    assert outcomes[0].detail is not None
    assert "no longer parses" in outcomes[0].detail
    assert [g["graph_id"] for g in hub.client.get("/api/graphs").json()] == [seeded]
    assert hub.default_adapter(IReadGraphRepository).get_enabled_by_name("raced") is None


def test_retire_and_enable_each_take_the_graph_name_lock(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _packaged(tmp_path, "locked")
    _sync(hub, _written(tmp_path))
    graph = hub.default_adapter(IReadGraphRepository).get_enabled_by_name("locked")
    assert graph is not None
    lifecycle = hub.resolve(default_tenant(hub.engine), GraphLifecycleService)

    def _locked_names() -> list[str]:
        with hub.engine.connect() as conn:
            rows = conn.execute(
                hub_scoped(sa.select(s.keyed_locks.c.key).where(s.keyed_locks.c.namespace == "graph_name"))
            ).all()
        return [row.key for row in rows]

    lifecycle.retire(graph, by="operator")
    after_retire = _locked_names()
    with hub.engine.begin() as conn:
        conn.execute(hub_scoped(sa.delete(s.keyed_locks).where(s.keyed_locks.c.namespace == "graph_name")))
    lifecycle.enable(graph, by="operator")

    assert after_retire == ["locked"]
    assert _locked_names() == ["locked"]


#: The step each packaged action stood for before the packaged graphs named actions.
_PRE_ACTION_RUN = {
    "land": [{"name": "land-every-repo", "command": "python3 -m blizzard.hub.graphs.scripts.land_pr_ci"}],
    "record-findings": [
        {"name": "materialize-review-findings", "command": "python3 -m blizzard.hub.graphs.scripts.review_deliver"}
    ],
    "garden-deliver": [
        {
            "name": "materialize-garden-artifacts",
            "command": "python3 -m blizzard.hub.graphs.scripts.garden_deliver --delta delta --proposals docket",
        }
    ],
}


def _string_keyed(node: object) -> TypeIs[dict[str, object]]:
    return isinstance(node, dict)


def _pre_action_body(body: dict[str, object]) -> dict[str, object]:
    """``body`` as the packaged set shipped it before its hub nodes named actions: each action back to its
    step, each land node's wait back to thirty minutes, and ``resolve`` reading the step's own log."""
    nodes = body["nodes"]
    assert _string_keyed(nodes)
    for node in nodes.values():
        assert _string_keyed(node)
        action = node.pop("action", None)
        if action is None:
            continue
        assert isinstance(action, str)
        node.pop("with", None)
        node["run"] = _PRE_ACTION_RUN[action]
        if "poll_timeout" in node:
            node["poll_timeout"] = 1800
    resolve = nodes.get("resolve")
    if resolve is not None:
        assert _string_keyed(resolve)
        prompt = resolve["prompt"]
        assert isinstance(prompt, str)
        assert "the `hub-log.land` log" in prompt
        resolve["prompt"] = prompt.replace("the `hub-log.land` log", "the `hub-log.land-every-repo` log")
    return body


def test_a_store_holding_the_pre_action_packaged_set_mints_one_new_version_of_each_graph_changed_beyond_its_run(
    tmp_path: Path,
) -> None:
    hub = build_hub(tmp_path)
    pre_action: dict[str, str] = {}
    for graph in PACKAGED.files:
        # Minted from the packaged doc, since mint now refuses `run:`, but stored as the pre-action text: the
        # stored definition is all reconciliation reads.
        body = _pre_action_body(graph.body)
        minted, _ = hub.default_adapter(GraphMintService).mint(
            graph.doc, definition_yaml=YAML_CODEC.encode(body).decode()
        )
        pre_action[graph.doc.name] = minted.graph_id
    chunk_id = hub.client.post("/api/chunks", json={"tokens": ["default:1"]}).json()["chunk_id"]
    assert hub.client.patch(f"/api/chunks/{chunk_id}", json={"graph_id": pre_action["bas-dwf"]}).status_code == 202
    hub.clock.advance(timedelta(minutes=1))

    first = _sync(hub, PACKAGED)
    second = _sync(hub, PACKAGED)

    assert sorted(_statuses(first)) == [
        ("adv-dwf", "minted"),
        ("bas-dwf", "minted"),
        ("bas-hwf", "minted"),
        ("default-delivery", "up-to-date"),
        # Their hub nodes changed only from `run:` to the action each step named.
        ("garden-routine", "up-to-date"),
        ("ideation", "up-to-date"),
    ]
    assert all(o.graph_id != pre_action[o.name] for o in first if o.status is GraphSyncStatus.MINTED)
    assert {o.status for o in second} == {GraphSyncStatus.UP_TO_DATE}
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["graph_id"] == pre_action["bas-dwf"]


def test_a_store_holding_the_packaged_set_with_its_actions_as_run_reconciles_up_to_date(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    for graph in PACKAGED.files:
        body = graph.body
        nodes = body["nodes"]
        assert _string_keyed(nodes)
        for node in nodes.values():
            assert _string_keyed(node)
            action = node.pop("action", None)
            if action is not None:
                assert isinstance(action, str)
                node.pop("with", None)
                node["run"] = _PRE_ACTION_RUN[action]
        hub.default_adapter(GraphMintService).mint(graph.doc, definition_yaml=YAML_CODEC.encode(body).decode())

    assert {o.status for o in _sync(hub, PACKAGED)} == {GraphSyncStatus.UP_TO_DATE}


def test_the_sync_route_reconciles_the_packaged_set_the_hub_was_built_over(tmp_path: Path) -> None:
    """A substituted :class:`PackagedGraphs` is the set the registered reconciliation reads, not the wheel's."""
    _packaged(tmp_path, "substituted")
    hub = build_hub(tmp_path, graphs=_written(tmp_path))

    body = hub.client.post("/api/graphs/sync", json={}).json()

    assert [(e["name"], e["status"]) for e in body["entries"]] == [("substituted", "minted")]
