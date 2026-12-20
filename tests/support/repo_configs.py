"""Hand-built repository records, forges, project links and :class:`ProjectRepoConfig` values for the unit tier."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime

from winter_fleet.foundation.project_colors import ProjectColor
from winter_fleet.hub.domain.config.changes import ChangeContext, Door
from winter_fleet.hub.domain.config.credential_naming import CredentialId
from winter_fleet.hub.domain.config.forges import ConfiguredForge, ForgeFields, ForgeId
from winter_fleet.hub.domain.config.repositories import ConfiguredRepository, RepositoryFields, RepositoryId
from winter_fleet.hub.domain.projects.links import RepositoryLink
from winter_fleet.hub.domain.projects.model import Project, ProjectId
from winter_fleet.hub.domain.projects.repo_config import ProjectRepoConfig

AT = datetime(2026, 11, 11, 9, 0, tzinfo=UTC)
FORGE = ForgeId("frg_fixture")
_CTX = ChangeContext(actor="usr_alice", door=Door.CLI)
PROJECT = Project.new("winter", "Winter", ProjectColor.TEAL, _CTX, at=AT)[0]


def repository(
    repo: str, *, base_branch: str = "main", retired_at: datetime | None = None, owner: str = "acme"
) -> ConfiguredRepository:
    """The record of ``owner/repo`` on :data:`FORGE`, id ``repo_<repo>``."""
    fields = RepositoryFields(FORGE, owner, repo, base_branch, credential_id=CredentialId("cred_token"))
    record = ConfiguredRepository.new(repo, None, fields, _CTX, at=AT, repository_id=RepositoryId(f"repo_{repo}"))[0]
    return replace(record, retired_at=retired_at)


def forge(api_base: str = "http://forge.fixture") -> ConfiguredForge:
    """:data:`FORGE`, a GitHub-kind forge at ``api_base``."""
    return ConfiguredForge(
        forge_id=FORGE,
        slug="fixture",
        name="Fixture",
        kind="github",
        fields=ForgeFields(api_base, None),
        revision=1,
        created_at=AT,
        created_by="op",
    )


def link(record: ConfiguredRepository, *, base_branch: str | None = None) -> RepositoryLink:
    """:data:`PROJECT`'s link of ``record``, with its own branch when given."""
    made, _ = RepositoryLink.new(PROJECT, record.repository_id, _CTX, at=AT)
    return replace(made, base_branch=base_branch)


def config(
    links: Mapping[ProjectId, Sequence[RepositoryLink]],
    records: Sequence[ConfiguredRepository],
    forges: Sequence[ConfiguredForge] = (),
) -> ProjectRepoConfig:
    """The config a resolver reading exactly these would build."""
    return ProjectRepoConfig(
        links=links,
        records={record.repository_id: record for record in records},
        forges={each.forge_id: each for each in forges},
    )
