"""The hub's offline operations, one command-local service each, and the typed tenant accessors they walk.

None of them opens a store or names a container: the local root lends each what its constructor declares."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from sqlalchemy.exc import SQLAlchemyError

from winter_fleet.foundation.roles import dto
from winter_fleet.foundation.secrets.factories import secret_cipher
from winter_fleet.foundation.secrets.rotation import RotationResult
from winter_fleet.foundation.secrets.sealing import IResealSecretRepository, IRotatableKeyProvider
from winter_fleet.hub.config import ConfigError, HubConfig, StoreUrl, legacy_variable_value
from winter_fleet.hub.domain.config.authoring import ConfigAuthoring
from winter_fleet.hub.domain.config.carry_over import ExistingConfig, ImportResult, IReadConfigImports
from winter_fleet.hub.domain.config.credentials import IReadCredentialRepository
from winter_fleet.hub.domain.config.forge_check import ForgeCheck
from winter_fleet.hub.domain.config.forges import IReadForgeRepository
from winter_fleet.hub.domain.config.legacy_keys import LegacyKeys
from winter_fleet.hub.domain.config.repositories import IReadRepositoryRecordRepository
from winter_fleet.hub.domain.config.secrets import ISecretCatalog
from winter_fleet.hub.domain.config.work_sources import IReadWorkSourceRepository
from winter_fleet.hub.domain.projects.declarations import ImportLinks
from winter_fleet.hub.domain.projects.model import IReadProjectRepository
from winter_fleet.hub.scopes.environ import HubEnviron
from winter_fleet.hub.secrets.rotation import rotate_keys
from winter_fleet.hub.store.errors import HubStoreConnections
from winter_fleet.hub.store.forge_check_reads import UnreadableStore, read_forge_addresses
from winter_fleet.hub.tenancy import TenantId


@dto
@dataclass(frozen=True)
class ImportTenants:
    """The open tenants by id and name, and one named accessor per service the import takes from its tenant."""

    open_tenants: Callable[[], Mapping[TenantId, str]]
    authoring: Callable[[TenantId], ConfigAuthoring]
    imports: Callable[[TenantId], IReadConfigImports]
    secrets: Callable[[TenantId], ISecretCatalog]
    work_sources: Callable[[TenantId], IReadWorkSourceRepository]
    repositories: Callable[[TenantId], IReadRepositoryRecordRepository]
    forges: Callable[[TenantId], IReadForgeRepository]
    credentials: Callable[[TenantId], IReadCredentialRepository]
    projects: Callable[[TenantId], IReadProjectRepository]


@dto
@dataclass(frozen=True)
class RotationTenants:
    """Every open tenant's sealed secrets."""

    sealed_secrets: Callable[[], Iterable[IResealSecretRepository]]


def legacy_import_tenant(open_tenants: Mapping[TenantId, str], *, named: TenantId | None) -> TenantId:
    """The tenant an import writes into: the named one, which must be open, else the only open one."""
    if named is not None:
        if named not in open_tenants:
            raise ConfigError(f"no open tenant has the id {named}")
        return named
    if len(open_tenants) == 1:
        return next(iter(open_tenants))
    if not open_tenants:
        raise ConfigError("the hub holds no open tenant to import into")
    listing = "; ".join(f"{tenant} ({name})" for tenant, name in sorted(open_tenants.items()))
    raise ConfigError(f"the hub holds several tenants — name the one to import into with --tenant: {listing}")


class LegacyImport:
    """``config import-legacy``: the legacy keys carried into one tenant's records, linking what it creates to that
    tenant's only project."""

    def __init__(self, tenants: ImportTenants, environ: HubEnviron, legacy: LegacyKeys) -> None:
        self._tenants = tenants
        self._environ = environ
        self._legacy = legacy

    def run(self, *, tenant: TenantId | None) -> ImportResult:
        """Import into ``tenant``, or into the hub's only open tenant when none is named."""
        tenants = self._tenants
        into = legacy_import_tenant(tenants.open_tenants(), named=tenant)
        authoring = tenants.authoring(into)
        imports = tenants.imports(into)
        credentials = tenants.credentials(into)
        existing = ExistingConfig(
            secrets=frozenset(secret.name for secret in tenants.secrets(into).list_all()),
            work_sources=tuple(tenants.work_sources(into).list_all(include_retired=True)),
            repositories=tuple(tenants.repositories(into).list_all(include_retired=True)),
            forges=tuple(tenants.forges(into).list_all(include_retired=True)),
            credentials=tuple(credentials.list_all(include_retired=True)),
            credential_slugs=credentials.held_slugs(),
        )
        return authoring.import_legacy(
            self._legacy,
            {name: legacy_variable_value(name, self._environ.values) or "" for name in self._legacy.variables},
            imports.commit_coordinates(),
            existing,
            recorded=imports.recorded(),
            links=ImportLinks(tenants.projects(into)),
        )


class KeyRotation:
    """``secret rotate-key``: every open tenant's secrets re-sealed under the hub's current key."""

    def __init__(self, tenants: RotationTenants, keys: IRotatableKeyProvider) -> None:
        self._tenants = tenants
        self._keys = keys

    def run(self) -> RotationResult:
        return rotate_keys(list(self._tenants.sealed_secrets()), self._keys, secret_cipher)


def require_store(config: HubConfig) -> None:
    """Refuse a sqlite store that is not there, rather than have opening it create one."""
    path = StoreUrl(config.db_url).path
    if path is not None and not path.exists():
        raise ConfigError(f"{config.root} holds no store at {path}; nothing to check")


class ForgePreflight:
    """``config check-forges``: the store's forge address columns read, never written, then judged."""

    def __init__(self, connections: HubStoreConnections) -> None:
        self._connections = connections

    def run(self) -> ForgeCheck:
        # The borrowed engine, not ``connections.read``: that would wrap and log a fault this verb answers itself.
        try:
            with self._connections.engine.connect() as conn:
                return ForgeCheck.of(read_forge_addresses(conn))
        except (UnreadableStore, SQLAlchemyError) as exc:
            raise ConfigError(f"cannot read the store's forge addresses: {exc}") from exc
