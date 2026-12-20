"""A ``github.app-installation`` credential behind the forge authorization boundary (component tier), over a migrated
store holding the App's key, the tenant's live configuration, real ``GitHubLanding`` adapters, and the production
work-source registry, against a GitHub App's side of GitHub on a mock transport: how one installation shares budget,
write lock and token across repositories and scopes, and how its builds meet a replaced key, a suspended or silent
installation, and a withdrawn grant."""

from __future__ import annotations

from collections.abc import Iterator, MutableMapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from sqlalchemy import update

from tests.support.github_app import API_BASE, APP_ID, FULL_GRANT, INSTALLATION_ID, AppGitHub, app_key_pem
from tests.support.scaffolding import (
    OP,
    config_authoring,
    configured_core,
    default_tenant,
    migrated_hub_at,
    seed_forge,
    seed_token_credential,
    tenant_live,
)
from tests.support.work_source_registry_ops import annotator_of
from winter_fleet.foundation.clock import ControlledClock, FixedClock
from winter_fleet.foundation.secrets.factories import secret_cipher
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.delivery.action_loop import ActionLoop
from winter_fleet.hub.domain.chunk.model import WorkRef
from winter_fleet.hub.domain.config.capabilities import Capability
from winter_fleet.hub.domain.config.credential_bindings import (
    CREDENTIAL_BINDINGS,
    CredentialBinding,
    GitHubAppInstallationBinding,
)
from winter_fleet.hub.domain.config.credentials import CredentialDraft
from winter_fleet.hub.domain.config.forges import DEFAULT_RATE_RESERVE
from winter_fleet.hub.domain.config.repositories import RepositoryDraft, RepositoryId
from winter_fleet.hub.domain.config.secrets import SecretName
from winter_fleet.hub.domain.config.work_sources import WorkSourceFields, WorkSourceId
from winter_fleet.hub.domain.garden.proposals.resolution import GardenProposalDeliveryResolution
from winter_fleet.hub.domain.kernel.forge_refusals import AuthRefusal
from winter_fleet.hub.domain.work_items.editing import WorkItemEditService
from winter_fleet.hub.forge.auth import ForgeScope, ScopedAuthorizations
from winter_fleet.hub.forge.budget import BudgetKey, ForgeBudgets, ForgePriority
from winter_fleet.hub.forge.internal.authorizations import ForgeAuthorizations
from winter_fleet.hub.forge.internal.github_auth import InstallationTokens
from winter_fleet.hub.forge.internal.github_landing import GitHubLanding
from winter_fleet.hub.forge.landing import ForgeAuthRefused, ForgeCapabilityMissing, ForgeUnavailable
from winter_fleet.hub.forge.rates import rate_dialect
from winter_fleet.hub.forge.registry import ForgeBinding, ForgeRegistry, WriteLocks
from winter_fleet.hub.secrets import StoreSecretReader, hub_key_provider
from winter_fleet.hub.store.internal.credential_record_store import CredentialRecordStore
from winter_fleet.hub.store.internal.forge_record_store import ForgeRecordStore
from winter_fleet.hub.store.internal.repository_record_store import RepositoryRecordStore
from winter_fleet.hub.store.internal.secret_store import SecretStore
from winter_fleet.hub.store.internal.work_item_store import WorkItemStore
from winter_fleet.hub.store.internal.work_source_record_store import WorkSourceRecordStore
from winter_fleet.hub.store.schema import repositories, work_sources
from winter_fleet.hub.tenancy import StoreScope
from winter_fleet.hub.work_sources.held_reads import HeldReads
from winter_fleet.hub.work_sources.internal.client import WorkSourceClient
from winter_fleet.hub.work_sources.internal.factory import WorkSourceEntry
from winter_fleet.hub.work_sources.source import WorkSourceAuthRefused

_NOW = datetime(2026, 11, 14, 12, 0, 0, tzinfo=UTC)
_AUTHORITY = f"app/{APP_ID}/installation/{INSTALLATION_ID}"


@pytest.fixture(autouse=True)
def _app_binding_known(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the App binding one a credential may name, for this module's store and boundary alone."""
    binding = GitHubAppInstallationBinding()
    monkeypatch.setitem(cast(MutableMapping[str, CredentialBinding], CREDENTIAL_BINDINGS), binding.name, binding)


class _World:
    def __init__(self, tmp_path: Path) -> None:
        db_url = f"sqlite:///{tmp_path / 'hub.db'}"
        migrated_hub_at(db_url)
        self.engine = create_engine_from_url(db_url)
        keys = hub_key_provider({}, data_dir=tmp_path / "data")
        store_clock = FixedClock(_NOW)
        core = configured_core(self.engine, tmp_path, clock=store_clock)
        self.tenant_scope = core.tenants.open(StoreScope(default_tenant(self.engine))).resolver
        self.authoring = config_authoring(self.engine, keys=keys, clock=store_clock)
        self.clock = ControlledClock(_NOW)
        self.github = AppGitHub(clock=self.clock, rate_remaining=4000)
        self.authoring.create_secret(SecretName.parse("app-key"), self.github.private_pem, OP)
        self.forge_id = seed_forge(self.engine, API_BASE)
        self.credential_id = seed_token_credential(self.engine, self.authoring, self.forge_id, "app-key").credential_id
        self.widget = self._repository("widget")
        self.gadget = self._repository("gadget")
        self.source = self.authoring.create_work_source(
            "issues",
            None,
            WorkSourceFields(
                provider="github",
                locator="acme/widget",
                forge_id=self.forge_id,
                annotate=False,
                credential_id=self.credential_id,
            ),
            OP,
        ).work_source_id
        self._act_as_the_installation()
        live = tenant_live(self.tenant_scope)
        authorizations = ForgeAuthorizations(
            secrets=StoreSecretReader(
                catalog=self.tenant_scope.get(SecretStore),
                sealed=self.tenant_scope.get(SecretStore),
                cipher=secret_cipher(keys),
            ),
            forges=self.tenant_scope.get(ForgeRecordStore),
            tokens=InstallationTokens(clock=self.clock, transport=self.github.transport),
        )
        self.bindings: dict[str, ForgeBinding] = {}
        self.budgets = ForgeBudgets(clock=self.clock, dialects=rate_dialect, reserve_for=lambda _: DEFAULT_RATE_RESERVE)
        self.write_locks = WriteLocks()
        self.registry = ForgeRegistry(
            records=self.tenant_scope.get(RepositoryRecordStore),
            forges=self.tenant_scope.get(ForgeRecordStore),
            credentials=self.tenant_scope.get(CredentialRecordStore),
            objects=live.objects,
            authorizations=authorizations,
            build=self._build,
            capabilities={"github": GitHubLanding.OFFERED},
            budgets=self.budgets,
            write_locks=self.write_locks,
            dialects=rate_dialect,
        )
        self.sources = WorkSourceEntry.registry(
            records=self.tenant_scope.get(WorkSourceRecordStore),
            forges=self.tenant_scope.get(ForgeRecordStore),
            credentials=self.tenant_scope.get(CredentialRecordStore),
            objects=live.objects,
            authorizations=ScopedAuthorizations(authorizations, ForgeScope.WORK_SOURCE),
            users=core.resolver.get(IReadUserRepository),
            work_item_store=self.tenant_scope.get(WorkItemStore),
            edits=self.tenant_scope.get(WorkItemEditService),
            resolution=self.tenant_scope.get(GardenProposalDeliveryResolution),
            budgets=self.budgets,
            hold=HeldReads(self.clock),
            client=WorkSourceClient(transport=self.github.transport),
        )

    def _repository(self, repo: str) -> RepositoryId:
        draft = RepositoryDraft(owner="acme", repo=repo, base_branch="main")
        return self.authoring.create_repository(
            repo, None, draft.on(self.forge_id, credential_id=self.credential_id), OP
        ).repository_id

    def _act_as_the_installation(self) -> None:
        """Point both repositories and the work source at one App credential; no verb writes ``credential_id``
        yet."""
        credential = self.authoring.create_credential(
            CredentialDraft(
                slug="app",
                name=None,
                forge_id=self.forge_id,
                binding="github.app-installation",
                secret_name="app-key",
                settings={"app_id": APP_ID, "installation_id": INSTALLATION_ID},
            ),
            OP,
        )
        assert credential.authority == _AUTHORITY
        tenant = default_tenant(self.engine)
        with self.engine.begin() as conn:
            conn.execute(
                update(repositories)
                .where(repositories.c.tenant_id == tenant)
                .values(credential_id=credential.credential_id)
            )
            conn.execute(
                update(work_sources)
                .where(work_sources.c.tenant_id == tenant)
                .values(credential_id=credential.credential_id)
            )

    def _build(self, binding: ForgeBinding) -> GitHubLanding:
        self.bindings[binding.repo] = binding
        return GitHubLanding(binding, clock=self.clock, transport=self.github.transport)

    def land(self, loop: ActionLoop, repository: RepositoryId) -> str:
        """Read the base branch's tip through ``repository``'s landing role; the token it sent."""
        loop.submit(self.registry.refs(repository, priority=ForgePriority.LANDING).branch_tip("main")).result(5)
        return self.github.sent[-1]

    def ingest(self) -> str:
        """The ``Authorization`` header the work source's next request carries."""
        annotator_of(self.sources, self.source).marked_refs()
        return self.github.sent[-1]


@pytest.fixture
def world(tmp_path: Path) -> _World:
    return _World(tmp_path)


@pytest.fixture
def loop() -> Iterator[ActionLoop]:
    action_loop = ActionLoop()
    yield action_loop
    action_loop.stop()


def test_two_repositories_under_one_installation_share_its_budget_its_write_lock_and_its_token(
    world: _World, loop: ActionLoop
) -> None:
    widget_token = world.land(loop, world.widget)
    gadget_token = world.land(loop, world.gadget)

    widget, gadget = world.bindings["widget"], world.bindings["gadget"]
    assert widget.authorization.authority == gadget.authorization.authority == _AUTHORITY
    assert widget.write_lock() is gadget.write_lock() is world.write_locks.lock(world.forge_id, _AUTHORITY)
    assert widget_token == gadget_token and len(world.github.mints) == 1
    keys = [key for key, _reading in world.budgets.forge_readings(world.forge_id)]
    assert keys == [BudgetKey(world.forge_id, _AUTHORITY)]


def test_landing_and_the_work_source_share_the_installation_budget_but_never_a_token(
    world: _World, loop: ActionLoop
) -> None:
    landing = world.land(loop, world.widget)
    ingesting = world.ingest()

    assert landing != ingesting and len(world.github.mints) == 2
    assert world.bindings["widget"].authorization.authority == _AUTHORITY


def test_a_replaced_key_mints_under_its_new_revision_with_no_restart(world: _World, loop: ActionLoop) -> None:
    before = world.land(loop, world.widget)
    secret = world.tenant_scope.get(SecretStore).get("app-key")
    assert secret is not None

    world.authoring.replace_secret(secret, world.github.private_pem, OP)
    after = world.land(loop, world.widget)

    assert before != after and len(world.github.mints) == 2 and world.github.reads == 2


def test_a_key_github_does_not_hold_refuses_the_landing_build_as_key_rejected(world: _World) -> None:
    secret = world.tenant_scope.get(SecretStore).get("app-key")
    assert secret is not None
    world.authoring.replace_secret(secret, app_key_pem(1), OP)

    with pytest.raises(ForgeAuthRefused) as refused:
        world.registry.refs(world.widget, priority=ForgePriority.LANDING)

    assert refused.value.refusal is AuthRefusal.KEY_REJECTED
    assert refused.value.diagnostic.credential == "app"


def test_a_work_source_build_calls_no_forge_and_its_first_call_is_refused_for_a_suspended_installation(
    world: _World,
) -> None:
    world.github.suspend()

    source = world.sources.get(WorkSourceId(world.source))
    assert source is not None and (world.github.reads, len(world.github.mints)) == (0, 0)
    with pytest.raises(WorkSourceAuthRefused) as refused:
        source.fetch(WorkRef(source=world.source, ref="7"))

    assert refused.value.refusal is AuthRefusal.INSTALLATION_SUSPENDED
    assert "Unsuspend the App's installation." in str(refused.value)


def test_an_installation_read_the_forge_does_not_answer_is_an_unavailable_forge_at_the_landing_build(
    world: _World,
) -> None:
    world.github.read_status = 502

    with pytest.raises(ForgeUnavailable):
        world.registry.refs(world.widget, priority=ForgePriority.LANDING)


def test_a_grant_withdrawn_after_it_was_read_narrows_the_next_hand_out(world: _World, loop: ActionLoop) -> None:
    world.land(loop, world.widget)
    assert Capability.CHECKS_READ in world.registry.authorization(world.widget).offered
    world.github.grant({k: v for k, v in FULL_GRANT.items() if k != "checks"})
    world.clock.advance(timedelta(hours=1))

    world.land(loop, world.widget)

    assert Capability.CHECKS_READ not in world.registry.authorization(world.widget).offered
    with pytest.raises(ForgeCapabilityMissing):
        loop.submit(world.registry.checks(world.widget, priority=ForgePriority.LANDING).checks("abc")).result(5)
