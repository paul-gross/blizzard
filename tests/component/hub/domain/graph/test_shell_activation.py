"""Default installation and packaged reconciliation share the enabled mint rules."""

from datetime import timedelta
from pathlib import Path

import pytest

from tests.support.scaffolding import build_hub
from winter_fleet.hub.documents import YAML_CODEC
from winter_fleet.hub.domain.graph.authoring import DefaultGraphService, GraphMintService
from winter_fleet.hub.domain.graph.model import IReadGraphRepository
from winter_fleet.hub.domain.graph.validation import GraphValidationError
from winter_fleet.hub.graph_sync import GraphReconciliation, GraphSyncStatus
from winter_fleet.hub.graphs import GraphFile, PackagedGraphs

_SOURCE = """
name: local-check
entry: verify
nodes:
  verify:
    mode: shell
    checks: [test_web]
    judgement:
      choices:
        pass: {description: green, to: done}
        fail: {description: red, to: escalate}
"""


def test_install_and_reconcile_without_definitions_or_runners(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    packaged = PackagedGraphs(tmp_path / "graphs")
    file = GraphFile(packaged.root / "default" / "graph.yaml")
    file.path.parent.mkdir(parents=True)
    sync = GraphReconciliation(
        hub.default_adapter(GraphMintService),
        hub.default_adapter(IReadGraphRepository),
        YAML_CODEC,
        packaged,
        default_name=lambda: "local-check",
    )
    install = hub.default_adapter(DefaultGraphService)
    file.path.write_text(_SOURCE.replace("checks: [test_web]", "checks: [make test]"))
    with pytest.raises(GraphValidationError, match="checks"):
        install.ensure_default(file.doc, definition_yaml=file.text)
    assert sync.outcomes()[0].status == GraphSyncStatus.FAILED
    file.path.write_text(_SOURCE)
    graph = install.ensure_default(file.doc, definition_yaml=file.text)
    assert graph.nodes[0].mode == "shell"
    assert sync.outcomes()[0].status == GraphSyncStatus.UP_TO_DATE
    hub.clock.advance(timedelta(minutes=1))
    file.path.write_text(_SOURCE.replace("test_web", "lint"))
    assert sync.outcomes()[0].status == GraphSyncStatus.MINTED
    file.path.write_text(_SOURCE.replace("shell", "invalid"))
    assert sync.outcomes()[0].status == GraphSyncStatus.FAILED
    hub.clock.advance(timedelta(minutes=1))
    legacy = _SOURCE.replace("    mode: shell\n", "").replace("judgement:", "judgement:\n      prompt: Decide")
    file.path.write_text(legacy)
    assert sync.outcomes()[0].status == GraphSyncStatus.MINTED
    file.path.write_text(legacy.replace("checks:", "mode: agent\n    checks:"))
    assert sync.outcomes()[0].status == GraphSyncStatus.UP_TO_DATE
