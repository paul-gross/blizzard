"""A visit uses captured history when present, otherwise the standing repository's history."""

from datetime import UTC, datetime, timedelta

import pytest

from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.repository_history import RepositoryHistory
from winter_fleet.hub.domain.actions.visit import LandingProject, VisitRepositories, resolve_visit
from winter_fleet.hub.domain.artifact.model import StoredArtifact
from winter_fleet.hub.domain.config.credential_naming import CredentialId
from winter_fleet.hub.domain.config.forges import ConfiguredForge, ForgeFields, ForgeId
from winter_fleet.hub.domain.config.repositories import ConfiguredRepository, RepositoryFields, RepositoryId
from winter_fleet.hub.domain.graph.actions import LAND

_MINTED = datetime(2026, 3, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("histories", "expected"),
    [
        (None, RepositoryHistory.LINEAR),
        ({}, RepositoryHistory.LINEAR),
        ({"other": "any"}, RepositoryHistory.LINEAR),
        ({"repo_widget": "single-commit"}, "single-commit"),
        ({"repo_widget": "any"}, "any"),
    ],
)
def test_retired_standing_repository_history_and_captured_override(
    histories: dict[str, str] | None, expected: str
) -> None:
    forge_id = ForgeId("frg_github")
    forge = ConfiguredForge(
        forge_id=forge_id,
        slug="github",
        name="github",
        kind="github",
        fields=ForgeFields("https://api.github.com", None),
        revision=1,
        created_at=_MINTED,
        created_by="op",
    )
    repo = ConfiguredRepository(
        repository_id=RepositoryId("repo_widget"),
        slug="widget",
        name="widget",
        fields=RepositoryFields(
            forge_id=forge_id,
            owner="acme",
            repo="widget",
            base_branch="main",
            credential_id=CredentialId("cred_token"),
            history=RepositoryHistory.LINEAR,
        ),
        revision=1,
        created_at=_MINTED - timedelta(days=1),
        created_by="op",
        retired=True,
        retired_at=_MINTED + timedelta(days=1),
    )
    commit = StoredArtifact(
        kind=ArtifactKind.GIT_COMMIT,
        name="work",
        data=f"feature:{'a' * 40}",
        repo="acme/widget",
        forge=None,
        artifact_id="art_work",
        chunk_id="ch1",
        node_id="n1",
        node_name="build",
        epoch=1,
    )

    result = resolve_visit(
        [commit],
        action="land",
        spec=LAND,
        project=LandingProject(linked=frozenset({"repo_widget"})),
        minted_at=_MINTED,
        repositories=[repo],
        forges=[forge],
        branches={},
        histories=histories,
    )

    assert isinstance(result, VisitRepositories)
    assert result.resolution.targets[0].history == expected
