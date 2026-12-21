"""The ingest's own collaborators on the host's disk: the host an ingest runs into, the source hosts it reads through
the host loader, the ciphers under a host's key, and this host's records as its store states them; and the ingest built
over them and the borrowed command values."""

from __future__ import annotations

from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.roles import adapter_model, collaborator, domain_model
from winter_fleet.foundation.secrets.factories import secret_cipher
from winter_fleet.foundation.secrets.sealing import ISecretCipher
from winter_fleet.foundation.store.migrations import MigrationRunner
from winter_fleet.runner.config import HostWorkspace, ProjectBinding, SubscriptionDeclaration
from winter_fleet.runner.config_table import ConfigError
from winter_fleet.runner.host_config import (
    GRADUATION_PROCEDURE,
    RUNNER_PATH_KEYS,
    HostConfig,
    read_legacy_document,
)
from winter_fleet.runner.host_file import (
    HostFileEditor,
    bindings_literal,
    runner_table,
    runner_value,
    string_literal,
    with_runner_values,
)
from winter_fleet.runner.host_keys import ENV_HOST_SECRET_KEY, host_key_provider, key_environ, sealing_key_provider
from winter_fleet.runner.host_layout import HOST_CONFIG_FILENAME, HostLayout, hold_host
from winter_fleet.runner.host_record_seed import HostRecordReads
from winter_fleet.runner.host_settings_reader import HostSettingsReader
from winter_fleet.runner.hosting.graduation import Graduation
from winter_fleet.runner.hub.client import IHostRecordReader
from winter_fleet.runner.runtime import StoreResetRefused, set_aside_sqlite, sqlite_store_file, sqlite_url
from winter_fleet.runner.store.store_files import RunnerStoreFiles
from winter_fleet.runner.transfer.host_files import IHostFiles, IHostStoreFiles, NotAStoreFile
from winter_fleet.runner.transfer.hosts import (
    DeclaredBinding,
    DeclaredSubscription,
    DeclaredWorkspace,
    HeldRecords,
    HostDeclarations,
    IngestHost,
    ISourceHosts,
    RunnerDeclaration,
    SourceHost,
)
from winter_fleet.runner.transfer.ingest import IHereRecords, IHostCiphers, IIngestStores, ITokenFiles, RunnerIngest
from winter_fleet.runner.transfer.refusals import SourceUnsupported
from winter_fleet.runner.transfer.source import SQLITE_HEADER, SourceKind, classify_source

#: The variable a pre-host runner directory's ``.env`` holds its one token under, unless its file names another.
_PRE_HOST_TOKEN_VARIABLE = "BZ_HUB_TOKEN"


@adapter_model
@dataclass(frozen=True)
class IngestOptions:
    """What a verb lends its ingest beside the host and its hub calls: what answers on a socket path, the runner store's
    migrations at a URL, and the process environment a host's key is read from before its key directory."""

    holder: Callable[[Path], str | None]
    migrations: Callable[[str], MigrationRunner]
    environ: Mapping[str, str]


@collaborator
@dataclass(frozen=True)
class HostKeyCiphers:
    """The ciphers under a host directory's key: read from ``environ`` first and its ``data/secret-keys/``
    otherwise, as its service resolves it; a source's own directory key comes before ``environ``'s."""

    environ: Mapping[str, str]

    def cipher(self, root: Path) -> ISecretCipher | None:
        keys = host_key_provider(self.environ, HostLayout(root), mint=False)
        return None if keys is None else secret_cipher(keys)

    def sealing_cipher(self, root: Path, *, sealed_under: frozenset[str]) -> ISecretCipher:
        return secret_cipher(sealing_key_provider(self.environ, HostLayout(root), sealed_under=sealed_under))

    def source_ciphers(self, root: Path) -> tuple[ISecretCipher, ...]:
        layers = (
            host_key_provider({}, HostLayout(root), mint=False),
            host_key_provider(self.environ, HostLayout(root), mint=False)
            if key_environ(self.environ).get(ENV_HOST_SECRET_KEY)
            else None,
        )
        return tuple(secret_cipher(keys) for keys in layers if keys is not None)


_host_ciphers_conforms: type[IHostCiphers] = HostKeyCiphers


def declared_workspace(workspace: HostWorkspace, host_root: Path) -> DeclaredWorkspace:
    """``workspace`` as the transfer declaration of it, its root resolved against ``host_root``, the host that declared
    it."""
    return DeclaredWorkspace(
        id=workspace.id,
        root=workspace.root,
        provider=workspace.provider,
        envs=workspace.envs,
        max_environments=workspace.max_environments,
        repos=workspace.repos,
        base_branch=workspace.base_branch,
        prompt=workspace.prompt,
        prompt_file=workspace.prompt_file,
        prompt_package=workspace.prompt_package,
        git_timeout_seconds=workspace.git_timeout_seconds,
        winter_timeout_seconds=workspace.winter_timeout_seconds,
        effective_root=workspace.settings(host_root).effective_workspace_root,
    )


def declared_subscription(subscription: SubscriptionDeclaration) -> DeclaredSubscription:
    return DeclaredSubscription(
        slug=subscription.slug,
        name=subscription.name,
        provider=subscription.provider,
        credentials_path=subscription.credentials_path,
        sample_interval_seconds=subscription.sample_interval_seconds,
        usage_api_base=subscription.usage_api_base,
        unconfirmed_grace_seconds=subscription.unconfirmed_grace_seconds,
        assumed_reset_seconds=subscription.assumed_reset_seconds,
    )


def host_declarations(config: HostConfig) -> HostDeclarations:
    """What ``config``'s host file declares, as transfer values: the one mapping a host's declarations take, for this
    host and for a source alike."""
    return HostDeclarations(
        root=config.root,
        config_path=config.config_path,
        runners=tuple(
            RunnerDeclaration(
                name=entry.name,
                id=entry.id,
                subscription=entry.subscription,
                bindings=tuple(DeclaredBinding(b.project, b.workspace) for b in entry.bindings),
                errors=entry.errors,
            )
            for entry in config.runners
        ),
        workspaces=tuple(declared_workspace(workspace, config.root) for workspace in config.workspaces),
        subscriptions=tuple(declared_subscription(subscription) for subscription in config.subscriptions),
    )


def ingest_host(config: HostConfig) -> IngestHost:
    """The host ``config`` loads, as the host an ingest runs into."""
    return IngestHost(
        root=config.root,
        data_dir=config.layout.data_dir,
        ingested_dir=config.layout.ingested_dir,
        db_url=config.db_url,
        hub_url=config.hub_url,
        holds_host_token=bool(config.host_token.value),
        declared=host_declarations(config),
    )


@domain_model
@dataclass(frozen=True)
class _OpenSource:
    """A source's loaded host, and the text of its host file when that is not on disk."""

    config: HostConfig
    host_text: str | None = None


@collaborator
@dataclass(frozen=True)
class ConfigSourceHosts:
    """Source hosts read through the host loader, for the host ``host``. A source it has opened is kept by path, so the
    runner it resolves and the ``[[runner]]`` it carries are the ones its loaded configuration names."""

    host: HostConfig
    _opened: dict[Path, _OpenSource] = field(default_factory=dict[Path, _OpenSource])

    def kind(self, source: Path) -> SourceKind:
        directory: Graduation | None = None
        is_file = False
        header = b""
        if source.is_dir():
            directory = HostLayout(source).graduation()
        elif source.is_file():
            is_file = True
            with source.open("rb") as handle:
                header = handle.read(len(SQLITE_HEADER))
        return classify_source(
            str(source), directory=directory, is_file=is_file, header=header, host_config_filename=HOST_CONFIG_FILENAME
        )

    def legacy_socket(self, root: Path) -> Path:
        return HostLayout(root).legacy_socket_path

    def open_host(self, path: Path) -> SourceHost:
        try:
            config = HostConfig.load(path, flag_registry=self.host.flag_registry, strict=self.host.strict)
            store = sqlite_store_file(config.db_url)
        except (ConfigError, StoreResetRefused) as exc:
            raise SourceUnsupported(f"cannot read the source host at {path}: {exc}") from exc
        self._opened[path] = _OpenSource(config)
        return SourceHost(SourceKind.HOST_DIRECTORY, path, store, host_declarations(config))

    def legacy_store(self, path: Path) -> tuple[Path, str]:
        layout = HostLayout(path)
        store = layout.legacy_store_path
        try:
            legacy = read_legacy_document(layout)
        except ConfigError as exc:
            raise SourceUnsupported(str(exc)) from exc
        named = legacy.get("db_url")
        if named is not None and sqlite_url(store) != named and f"sqlite:///{store}" != named:
            raise SourceUnsupported(
                f"{layout.legacy_config_path} names its store at {named}, not {store}: graduation reads the "
                f"directory's own store only, so graduate it by hand ({GRADUATION_PROCEDURE})"
            )
        return store, str(legacy.get("token_env", _PRE_HOST_TOKEN_VARIABLE))

    def graduate(self, path: Path, *, runner_id: str, served: tuple[str, ...]) -> SourceHost:
        layout = HostLayout(path)
        store, token_env = self.legacy_store(path)
        try:
            config = HostConfig.graduated(
                path,
                read_legacy_document(layout),
                runner_id=runner_id,
                served=served,
                flag_registry=self.host.flag_registry,
                strict=self.host.strict,
            )
        except ConfigError as exc:
            raise SourceUnsupported(f"cannot graduate the runner file {layout.legacy_config_path}: {exc}") from exc
        self._opened[path] = _OpenSource(config, config.to_toml())
        return SourceHost(SourceKind.UNGRADUATED, path, store, host_declarations(config), token_env=token_env)

    def runner(self, source: SourceHost | None, name: str) -> RunnerDeclaration:
        config = self.host if source is None else self._open(source).config
        entry = config.sole_runner(name)
        return next(declared for declared in host_declarations(config).runners if declared.name == entry.name)

    def path_keys(self, source: SourceHost, runner: str) -> Mapping[tuple[str, ...], Path]:
        opened = self._open(source)
        table = self._table(opened, runner)
        found: dict[tuple[str, ...], Path] = {}
        for path_key in RUNNER_PATH_KEYS:
            value = runner_value(table, path_key.key, strict=self.host.strict)
            if isinstance(value, str) and value:
                located = Path(value).expanduser()
                found[path_key.key] = (located if located.is_absolute() else opened.config.root / located).resolve()
        return found

    def carried(
        self,
        source: SourceHost,
        runner: str,
        *,
        projects: tuple[DeclaredBinding, ...] | None,
        copies: Mapping[tuple[str, ...], Path],
    ) -> str:
        table = self._table(self._open(source), runner)
        values: dict[tuple[str, ...], str] = {}
        if projects is not None:
            values[("projects",)] = bindings_literal(tuple(ProjectBinding(b.project, b.workspace) for b in projects))
        for key, copied in copies.items():
            values[key] = string_literal(str(copied))
        try:
            return with_runner_values(table, values, strict=self.host.strict)
        except ConfigError as exc:
            raise SourceUnsupported(f"runner {runner}'s [[runner]] cannot be carried: {exc}") from exc

    def _open(self, source: SourceHost) -> _OpenSource:
        try:
            return self._opened[source.path]
        except KeyError:
            raise LookupError(
                f"{source.path} was not opened by this port; open it with open_host or graduate"
            ) from None

    def _table(self, opened: _OpenSource, runner: str) -> str:
        try:
            return runner_table(opened.config.layout, runner, strict=self.host.strict, text=opened.host_text)
        except ConfigError as exc:
            raise SourceUnsupported(str(exc)) from exc


_source_hosts_conforms: type[ISourceHosts] = ConfigSourceHosts


@dataclass(frozen=True)
class SeededHereRecords:
    """This host's workspaces and subscriptions from its store, as they stand once its file's tables are seeded."""

    host: HostConfig
    files: RunnerStoreFiles

    def held(self) -> HeldRecords:
        with self.files.host_reads(self.host.db_url) as stores:
            reads = HostRecordReads(
                self.host,
                stores.workspaces,
                stores.subscriptions,
                stores.workspace_prompt,
                HostSettingsReader(self.host, stores.settings, stores.pass_snapshot),
            )
            records = reads.seeded()
            try:
                recorded = reads.recorded_host_config(records)
            except ValueError as exc:
                raise ConfigError(str(exc)) from exc
        return HeldRecords(
            workspaces=tuple(declared_workspace(workspace, recorded.root) for workspace in recorded.workspaces),
            subscriptions=tuple(declared_subscription(subscription) for subscription in recorded.subscriptions),
            retired_workspace_ids=frozenset(record.key for record in records.retired_workspaces),
        )


_here_records_conforms: type[IHereRecords] = SeededHereRecords


def source_hosts(host: HostConfig) -> ConfigSourceHosts:
    return ConfigSourceHosts(host)


def host_ciphers(options: IngestOptions) -> HostKeyCiphers:
    return HostKeyCiphers(options.environ)


@collaborator
@dataclass(frozen=True)
class OfflineStoreFiles:
    """The store-file operations of the offline store verbs, which an ingest shares: the store-file lookup, store URL,
    set-aside and host hold."""

    def store_file(self, db_url: str) -> Path:
        try:
            return sqlite_store_file(db_url)
        except StoreResetRefused as exc:
            raise NotAStoreFile(str(exc)) from exc

    def store_url(self, database: Path) -> str:
        return sqlite_url(database)

    def set_aside(self, store: Path, *, now: datetime) -> tuple[Path, ...]:
        return set_aside_sqlite(store, now=now).moved

    @contextmanager
    def hold(
        self, root: Path, probe: Callable[[Path], str | None], refusal: Callable[[str], Exception]
    ) -> Generator[None]:
        layout = HostLayout(root)
        with hold_host(layout, (layout.socket_path, layout.legacy_socket_path), probe, lambda held: refusal(str(held))):
            yield


_store_files_conforms: type[IHostStoreFiles] = OfflineStoreFiles


def runner_ingest(
    host: HostConfig,
    sources: ConfigSourceHosts,
    stores: IIngestStores,
    tokens: ITokenFiles,
    ciphers: HostKeyCiphers,
    hub: IHostRecordReader,
    options: IngestOptions,
    files: IHostFiles,
    clock: IClock,
    records: SeededHereRecords,
) -> RunnerIngest:
    """The ingest into the host ``host``, reaching its hub through ``hub``."""
    return RunnerIngest(
        host=ingest_host(host),
        sources=sources,
        stores=stores,
        host_file=HostFileEditor(strict=host.strict),
        tokens=tokens,
        ciphers=ciphers,
        hub=hub,
        holder=options.holder,
        files=files,
        clock=clock,
        migrations=options.migrations,
        records=records,
    )
