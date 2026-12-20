"""``SeamCommitResolver`` — the garden delivery's commit check, asked of the cited repository's ``IForgeRefs`` on the
hub's ``ActionLoop`` (unit tier). The registry is a stub handing out stub roles; the loop is real, so the check crosses
threads as it does in the effect writer."""

from __future__ import annotations

import asyncio
import importlib
import json
import threading
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from winter_fleet.hub.delivery.action_loop import ActionLoop
from winter_fleet.hub.domain.config.capabilities import Capability
from winter_fleet.hub.domain.config.credential_naming import CredentialId, CredentialUnavailable
from winter_fleet.hub.domain.config.forges import (
    FORGE_KIND_CAPABILITIES,
    GITHUB_API_BASE,
    ConfiguredForge,
    ForgeFields,
    ForgeId,
    ForgeSlug,
    IReadForgeRepository,
)
from winter_fleet.hub.domain.config.repositories import (
    ConfiguredRepository,
    IReadRepositoryRecordRepository,
    RepositoryFields,
    RepositoryId,
    RepositorySlug,
)
from winter_fleet.hub.domain.config.work_sources import WorkSourceId
from winter_fleet.hub.domain.garden.delivery.validation import CommitResolution, ICommitResolver
from winter_fleet.hub.domain.kernel.forge_refusals import AuthRefusal, ClassifiedRefusal, ForgeDiagnostic
from winter_fleet.hub.domain.kernel.transactions import ReadTransaction, Transaction
from winter_fleet.hub.domain.projects.links import IReadProjectLinks, RepositoryLink, SourceLink
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.forge.budget import ForgeBudgetLow, ForgePriority
from winter_fleet.hub.forge.commit_check import SeamCommitResolver
from winter_fleet.hub.forge.landing import (
    BranchRules,
    CommitEvidence,
    CommitPresence,
    Comparison,
    ForgeAuthRefused,
    ForgeNotFound,
    ForgeObject,
    ForgeUnavailable,
    IForgeRefs,
    TreeEntry,
)

_SHA = "deadbeef"
_PROJECT = ProjectId("widgets")
_AUTHORED = datetime(2026, 9, 1, 8, 30, tzinfo=UTC)
_EVERY = FORGE_KIND_CAPABILITIES["github"]
_GITHUB = ConfiguredForge(
    forge_id=ForgeId("frg_github"),
    slug="github",
    name="GitHub",
    kind="github",
    fields=ForgeFields(GITHUB_API_BASE, None),
    revision=1,
    created_at=datetime(2026, 1, 1, tzinfo=UTC),
    created_by="op",
)


def _row(name: str) -> ConfiguredRepository:
    return ConfiguredRepository(
        repository_id=RepositoryId(f"repo_{name}"),
        slug=name,
        name=name,
        fields=RepositoryFields(
            forge_id=_GITHUB.forge_id,
            owner="acme",
            repo=name,
            base_branch="master",
            credential_id=CredentialId("cred_tok"),
        ),
        revision=1,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        created_by="op",
    )


class _Records(IReadRepositoryRecordRepository):
    def __init__(self, rows: list[ConfiguredRepository]) -> None:
        self.rows = rows

    def list_all(self, *, include_retired: bool) -> list[ConfiguredRepository]:
        return self.rows

    def get(self, repository_id: RepositoryId) -> ConfiguredRepository | None:
        raise NotImplementedError

    def get_many(
        self, repository_ids: list[RepositoryId], *, transaction: ReadTransaction | None = None
    ) -> dict[RepositoryId, ConfiguredRepository]:
        raise NotImplementedError

    def get_by_slug(self, slug: RepositorySlug) -> ConfiguredRepository | None:
        raise NotImplementedError

    def get_by_former_slug(self, slug: RepositorySlug) -> ConfiguredRepository | None:
        raise NotImplementedError

    def resolve(self, value: str) -> ConfiguredRepository | None:
        raise NotImplementedError

    def naming_credential(
        self, credential_id: CredentialId, *, transaction: Transaction | None = None
    ) -> list[ConfiguredRepository]:
        raise NotImplementedError


class _ForgeRecords(IReadForgeRepository):
    def list_all(self, *, include_retired: bool) -> list[ConfiguredForge]:
        return [_GITHUB]

    def get(self, forge_id: ForgeId) -> ConfiguredForge | None:
        raise NotImplementedError

    def get_many(
        self, forge_ids: list[ForgeId], *, transaction: ReadTransaction | None = None
    ) -> dict[ForgeId, ConfiguredForge]:
        raise NotImplementedError

    def get_by_slug(self, slug: ForgeSlug) -> ConfiguredForge | None:
        raise NotImplementedError

    def get_by_former_slug(self, slug: ForgeSlug) -> ConfiguredForge | None:
        raise NotImplementedError

    def get_by_api_base(self, api_base: str) -> ConfiguredForge | None:
        raise NotImplementedError

    def resolve(self, value: str) -> ConfiguredForge | None:
        raise NotImplementedError


class _Links(IReadProjectLinks):
    def __init__(self, linked: set[str]) -> None:
        self.linked = linked

    def repositories_of(
        self, project_id: ProjectId, *, transaction: ReadTransaction | None = None
    ) -> list[RepositoryLink]:
        return [
            RepositoryLink(project_id=project_id, repository_id=RepositoryId(f"repo_{name}"), revision=1)
            for name in sorted(self.linked)
        ]

    def source_link(self, project_id: ProjectId, work_source_id: WorkSourceId) -> SourceLink | None:
        raise NotImplementedError

    def repository_link(self, project_id: ProjectId, repository_id: RepositoryId) -> RepositoryLink | None:
        raise NotImplementedError

    def sources_of(self, project_id: ProjectId) -> list[SourceLink]:
        raise NotImplementedError

    def projects_linking_source(self, work_source_id: str) -> list[ProjectId]:
        raise NotImplementedError

    def source_links_for(
        self, pairs: Sequence[tuple[ProjectId, WorkSourceId]]
    ) -> dict[tuple[ProjectId, WorkSourceId], SourceLink]:
        raise NotImplementedError

    def repository_links_for(
        self, pairs: Sequence[tuple[ProjectId, RepositoryId]]
    ) -> dict[tuple[ProjectId, RepositoryId], RepositoryLink]:
        raise NotImplementedError

    def sources_of_projects(self, project_ids: Sequence[ProjectId]) -> dict[ProjectId, list[SourceLink]]:
        raise NotImplementedError

    def repositories_of_projects(
        self, project_ids: Sequence[ProjectId], *, transaction: ReadTransaction | None = None
    ) -> dict[ProjectId, list[RepositoryLink]]:
        raise NotImplementedError

    def projects_linking_sources(
        self, work_source_ids: Sequence[str], *, transaction: Transaction | None = None
    ) -> dict[str, list[ProjectId]]:
        raise NotImplementedError

    def linked_at(self, project_id: ProjectId, source: str, at: datetime) -> bool:
        raise NotImplementedError


class _Refs:
    """Answers ``commit_exists`` with ``answer``, raising it when it is an exception, or never when ``hang``."""

    def __init__(self, answer: CommitPresence | Exception, *, hang: bool = False) -> None:
        self.answer = answer
        self.hang = hang
        self.asked: list[str] = []
        self.cancelled = threading.Event()

    async def branch_tip(self, branch: str) -> str | None:
        raise NotImplementedError

    async def branch_rules(self, branch: str) -> BranchRules:
        raise NotImplementedError

    async def compare(self, base: str, head: str, *, complete: bool = False) -> Comparison:
        raise NotImplementedError

    async def commit_evidence(self, revision: str) -> CommitEvidence:
        raise NotImplementedError

    async def tree_evidence(self, revision: str) -> tuple[TreeEntry, ...]:
        raise NotImplementedError

    async def blob_evidence(self, revision: str) -> bytes:
        raise NotImplementedError

    async def advance_ref(self, branch: str, expected: str, revision: str) -> None:
        raise NotImplementedError

    async def merge_into(self, branch: str, revision: str, message: str) -> str | None:
        raise NotImplementedError

    async def create_ref(self, branch: str, revision: str) -> None:
        raise NotImplementedError

    async def delete_ref(self, branch: str) -> None:
        raise NotImplementedError

    async def commit_exists(self, revision: str) -> CommitPresence:
        self.asked.append(revision)
        if self.hang:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class _Forges:
    def __init__(self, refs: IForgeRefs | Exception, offered: frozenset[Capability] = _EVERY) -> None:
        self._refs = refs
        self._offered = offered
        self.built: list[RepositoryId] = []
        self.priorities: list[ForgePriority] = []

    def offered(self, forge: ConfiguredForge, repository: RepositoryId | None = None) -> frozenset[Capability]:
        return self._offered

    def refs(self, repository: RepositoryId, *, priority: ForgePriority) -> IForgeRefs:
        self.built.append(repository)
        self.priorities.append(priority)
        if isinstance(self._refs, Exception):
            raise self._refs
        return self._refs


@pytest.fixture
def loop() -> Iterator[ActionLoop]:
    action_loop = ActionLoop()
    yield action_loop
    action_loop.stop()


def _resolver(
    forges: _Forges, loop: ActionLoop, *, linked: set[str] | None = None, timeout: float = 10.0
) -> ICommitResolver:
    return SeamCommitResolver(
        repositories=_Records([_row("widget")]),
        forge_records=_ForgeRecords(),
        links=_Links({"widget"} if linked is None else linked),
        forges=forges,
        loop=loop,
        timeout=timeout,
    ).for_project(_PROJECT)


def test_a_delivered_commit_resolves_through_the_repositorys_refs(loop: ActionLoop) -> None:
    refs = _Refs(CommitPresence(exists=True, authored_at=_AUTHORED))
    forges = _Forges(refs)

    assert _resolver(forges, loop)("acme/widget", _SHA) == CommitResolution(exists=True, authored_at=_AUTHORED)
    assert forges.built == [RepositoryId("repo_widget")]
    assert refs.asked == [_SHA]


def test_the_commit_check_asks_at_sweeping_priority(loop: ActionLoop) -> None:
    forges = _Forges(_Refs(CommitPresence(exists=True)))

    _resolver(forges, loop)("widget", _SHA)

    assert forges.priorities == [ForgePriority.SWEEPING]


def test_a_commit_the_forge_does_not_hold_resolves_absent(loop: ActionLoop) -> None:
    assert _resolver(_Forges(_Refs(CommitPresence(exists=False))), loop)("widget", _SHA) == CommitResolution(
        exists=False
    )


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(ForgeUnavailable("down"), id="forge-unavailable"),
        pytest.param(ForgeNotFound(ForgeObject.REPOSITORY), id="repository-unseen"),
        pytest.param(ForgeBudgetLow(_AUTHORED, "low"), id="budget-low"),
    ],
)
def test_a_forge_that_cannot_say_degrades_to_none(loop: ActionLoop, failure: Exception) -> None:
    assert _resolver(_Forges(_Refs(failure)), loop)("widget", _SHA) is None


def test_a_refused_credential_degrades_to_none_and_warns_with_the_diagnostic_never_the_token(
    loop: ActionLoop,
) -> None:
    diagnostic = ForgeDiagnostic(
        status=401,
        operation="commit_exists",
        endpoint="GET /repos/{owner}/{repo}/commits/{ref}",
        repository="acme/widget",
        message="Bad credentials",
        documentation_url=None,
        request_id="ABCD:1234",
        accepted_permissions=None,
    )
    refused = ForgeAuthRefused(ClassifiedRefusal(AuthRefusal.CREDENTIAL_INVALID, diagnostic))

    with capture_logs() as logs:
        assert _resolver(_Forges(_Refs(refused)), loop)("widget", _SHA) is None

    warnings = [entry for entry in logs if entry["log_level"] == "warning"]
    assert len(warnings) == 1
    assert warnings[0]["refusal"] == "credential-invalid"
    assert warnings[0]["diagnostic"]["request_id"] == "ABCD:1234"
    assert warnings[0]["repository_id"] == "repo_widget"
    # Only the sanitized diagnostic travels: no field carries the secret or anything the forge was sent.
    assert set(warnings[0]) == {"event", "log_level", "repository_id", "refusal", "diagnostic"}
    assert "tok" not in json.dumps(warnings[0]["diagnostic"]).split('"')


def test_an_unusable_credential_degrades_to_none(loop: ActionLoop) -> None:
    forges = _Forges(CredentialUnavailable("deploy", retired=True))

    assert _resolver(forges, loop)("widget", _SHA) is None


def test_a_check_past_its_wait_degrades_to_none_and_cancels_the_future(loop: ActionLoop) -> None:
    refs = _Refs(CommitPresence(exists=True), hang=True)

    assert _resolver(_Forges(refs), loop, timeout=0.05)("widget", _SHA) is None
    assert refs.cancelled.wait(timeout=5)


@pytest.mark.parametrize(
    ("repo", "linked"),
    [pytest.param("gadget", None, id="no-record"), pytest.param("widget", set[str](), id="not-linked")],
)
def test_a_repository_no_link_resolves_degrades_to_none_without_a_forge(
    loop: ActionLoop, repo: str, linked: set[str] | None
) -> None:
    forges = _Forges(_Refs(CommitPresence(exists=True)))

    assert _resolver(forges, loop, linked=linked)(repo, _SHA) is None
    assert forges.built == []


def test_a_forge_not_offering_commits_read_degrades_to_none_without_asking(loop: ActionLoop) -> None:
    forges = _Forges(_Refs(CommitPresence(exists=True)), offered=_EVERY - {Capability.COMMITS_READ})

    assert _resolver(forges, loop)("widget", _SHA) is None
    assert forges.built == []


@pytest.mark.parametrize(
    ("module", "name"),
    [
        ("winter_fleet.hub.forge.internal.commit_resolver", "GitHubCommitResolver"),
        ("winter_fleet.hub.forge.repository_commits", "ICommitForge"),
        ("winter_fleet.hub.forge.repository_commits", "RepositoryCommitResolver"),
    ],
)
def test_the_direct_commit_resolvers_are_gone(module: str, name: str) -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module(module)
    package = Path(importlib.import_module("winter_fleet").__file__ or "").parent
    assert not [path for path in package.rglob("*.py") if f"class {name}" in path.read_text()]
