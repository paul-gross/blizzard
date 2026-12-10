"""``blizzard runner ingest`` — move one runner from another store into this host: its rows, configuration and token.

The source — a host directory, a reset archive, or a runner directory that has not graduated — is read only through a
migrated backup copy until its rows go. The copy, each configuration edit, and the removal touch separate files, so each
edit is skipped when made already and a re-run resumes from the ``host_ingests`` record. The order and windows are
recorded in ``bzh:crash-exemptions-runner``."""

from __future__ import annotations

from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from blizzard.foundation.clock import IClock
from blizzard.foundation.crash import crashpoint
from blizzard.foundation.logging import get_logger
from blizzard.foundation.roles import domain_model
from blizzard.foundation.runner_token_names import hub_token_variable
from blizzard.foundation.secrets.sealing import ISecretCipher, SealedValue
from blizzard.foundation.secrets.value import SecretValue
from blizzard.foundation.store.migrations import MigrationConnectionError, MigrationRefused, MigrationRunner
from blizzard.runner.config_table import ConfigError
from blizzard.runner.hosting.model import CLI, OPERATOR, HostingFact
from blizzard.runner.hub.client import HostRecord, HostRefused, HubClientError, IHostRecordReader
from blizzard.runner.hub.host_identity import HostIdentity, HostIdentityAlreadyRecorded, adopted
from blizzard.runner.hub.host_registration import standing_of
from blizzard.runner.hub.identity import HostStanding
from blizzard.runner.hub.sealed_tokens import (
    StoredTokenState,
    open_token,
    seal_token,
    token_set_command,
    unreadable_token,
)
from blizzard.runner.transfer.host_files import IHostFiles, NotAStoreFile
from blizzard.runner.transfer.hosts import (
    DeclaredBinding,
    DeclaredSubscription,
    DeclaredWorkspace,
    HeldRecords,
    IngestHost,
    ISourceHosts,
    RunnerDeclaration,
    SourceHost,
)
from blizzard.runner.transfer.paths import rebase_path_keys
from blizzard.runner.transfer.refusals import (
    HostNotHolding,
    SourceRunning,
    SourceTokenUnreadable,
    SourceUnsupported,
    TokenConflict,
    WorkspaceConflict,
)
from blizzard.runner.transfer.rows import HostIngest, RunnerArrival, WorkspacePromptConflict
from blizzard.runner.transfer.rules import (
    DeclaredRunner,
    WorkspaceShape,
    place_workspaces,
    refuse_archive_rename,
    refuse_binding_conflict,
    refuse_busy,
    refuse_declared_here,
    refuse_source_moved,
    refuse_standing,
    refuse_token_conflict,
    refuse_unscoped_source,
    resumes,
)
from blizzard.runner.transfer.runner_stores import (
    HeldBinding,
    IRunnerBoundReadsFactory,
    IRunnerBoundStores,
    IRunnerBoundStoresFactory,
    RunnerStoreView,
)
from blizzard.runner.transfer.source import SourceKind

__all__ = [
    "INGEST_COMMAND",
    "IHostCiphers",
    "IHostFileEditor",
    "IIngestStores",
    "ITokenFiles",
    "IngestOutcome",
    "IngestRequest",
    "RunnerIngest",
]

INGEST_COMMAND = "blizzard runner ingest"

_CP_AFTER_COPY = crashpoint(
    "ingest.after-copy.before-config",
    "the runner's rows and its ingest record are in this host's store; no configuration edit made yet",
)
_CP_AFTER_CONFIG = crashpoint(
    "ingest.after-config.before-removal",
    "this host holds the runner's configuration and the source's .env token line is gone; its rows are still there",
)

#: The revision from which every runner-owned table carries its runner, so one runner's rows can be removed from a
#: store that holds others.
_RUNNER_SCOPE_REVISION = "20261029_1000_takeover_entries"

_log = get_logger("blizzard.runner.ingest")


@domain_model
@dataclass(frozen=True)
class IngestRequest:
    """What the operator asked for: the ``source``, the ``runner`` by name or id, and the new ``workspace_id`` its
    workspace takes here, if any."""

    source: Path
    runner: str
    workspace_id: str | None = None


@domain_model
@dataclass(frozen=True)
class IngestOutcome:
    """What an ingest did: the runner, whether it resumed an interrupted ingest, and the source files it moved aside."""

    runner_id: str
    runner_name: str
    resumed: bool
    set_aside: tuple[Path, ...] = ()


class IHereRecords(Protocol):
    """This host's workspaces and subscriptions as its store's records state them — never its file's tables."""

    def held(self) -> HeldRecords:
        """Seed each of the file's tables the store holds no record of, then the active records; asked only while
        this host is held."""
        ...


class IIngestStores(IRunnerBoundReadsFactory, IRunnerBoundStoresFactory, Protocol):
    """The stores an ingest reads and writes, each named by its URL: the store-wide reads here, and one runner's
    through the reads :meth:`reads_for` binds, or the stores :meth:`for_runner` binds to move its rows."""

    def named_runners(self, url: str) -> tuple[str, ...]:
        """The runners the identity rows of the store at ``url`` name."""
        ...

    def host_identity(self, url: str) -> HostIdentity | None:
        """The host identity the store at ``url`` recorded, if any."""
        ...

    def held_bindings(self, url: str) -> tuple[HeldBinding, ...]:
        """Every held binding of every runner the store at ``url`` names."""
        ...

    def sealed_key_ids(self, url: str) -> frozenset[str]:
        """The key generations the store at ``url``'s hub-token rows are sealed under."""
        ...


class IHostFileEditor(Protocol):
    """The host-file edits an ingest makes to the host at ``root``, and the re-read that tells whether one is made."""

    def declared(self, root: Path, table: str, key: str) -> frozenset[str]:
        """The ``key`` of every ``[[table]]`` the host file holds now."""
        ...

    def append_workspace(self, root: Path, workspace: DeclaredWorkspace) -> None: ...
    def append_subscription(self, root: Path, subscription: DeclaredSubscription) -> None: ...
    def append_runner(self, root: Path, table: str) -> None: ...


class ITokenFiles(Protocol):
    """A runner token in a host directory's ``.env``."""

    def held(self, root: Path, token_env: str) -> str:
        """The token ``.env`` assigns ``token_env``, or ``""``."""
        ...

    def remove(self, root: Path, token_env: str) -> None: ...


class IHostCiphers(Protocol):
    """The ciphers under a host's key: this host's, resolved as its service resolves it, and a source's own."""

    def cipher(self, root: Path) -> ISecretCipher | None:
        """The cipher under the key of the host at ``root``, never minted; ``None`` when it holds no key."""
        ...

    def sealing_cipher(self, root: Path, *, sealed_under: frozenset[str]) -> ISecretCipher:
        """The cipher the host at ``root`` seals under, its first key generation minted when it holds none; raises
        :class:`ConfigError` as :func:`~blizzard.runner.host_keys.sealing_key_provider` does for ``sealed_under``,
        the generations its rows are sealed under."""
        ...

    def source_ciphers(self, root: Path) -> tuple[ISecretCipher, ...]:
        """The ciphers a source host directory's row may open under, never minted: its own key directory's, then
        the invoking environment's key, which a source sharing this host's environment was sealed under."""
        ...


@domain_model
@dataclass(frozen=True)
class _SourceCopy:
    """A migrated backup copy of a source store: its URL, and whether the source was at a revision that scopes every
    runner table by runner, which a runner-by-runner removal needs."""

    url: str
    runner_scoped: bool


@domain_model
@dataclass(frozen=True)
class _ConfigPlan:
    """The configuration edits an ingest makes, each skipped when already made."""

    workspaces: tuple[DeclaredWorkspace, ...] = ()
    workspace_ids: Mapping[str, str] | None = None
    subscription: DeclaredSubscription | None = None
    runner_table: str | None = None
    files: tuple[tuple[Path, Path], ...] = ()


@dataclass(frozen=True)
class RunnerIngest:
    """Ingests runners into the host ``host``."""

    host: IngestHost
    sources: ISourceHosts
    stores: IIngestStores
    host_file: IHostFileEditor
    tokens: ITokenFiles
    ciphers: IHostCiphers
    hub: IHostRecordReader
    #: What answers on a socket path, if anything.
    holder: Callable[[Path], str | None]
    files: IHostFiles
    clock: IClock
    #: The migrations of the runner store at a source copy's URL.
    migrations: Callable[[str], MigrationRunner]
    #: This host's workspace and subscription records, which the moving runner's are placed against.
    records: IHereRecords

    def run(self, request: IngestRequest) -> IngestOutcome:
        """Ingest the runner ``request`` names, or complete an ingest of it interrupted part-way. Raises an
        :class:`IngestRefused` naming why it cannot."""
        kind = self.sources.kind(request.source)
        path = self.files.resolved(request.source)
        if path == self.host.root:
            raise SourceUnsupported(f"{path} is this host; name another host directory or an archive store")
        with (
            self._held(self.host.root, "this host"),
            self._held(path, "the source") if kind is SourceKind.HOST_DIRECTORY else nullcontext(),
            self._answering(self.sources.legacy_socket(path)) if kind is SourceKind.UNGRADUATED else nullcontext(),
        ):
            source = self._source(kind, path)
            return self._ingest(source, request)

    @contextmanager
    def _held(self, root: Path, which: str) -> Generator[None, None, None]:
        """The host directory ``root`` held for the run: its lock taken, and nothing answering on its sockets."""
        with self.files.hold(
            root,
            self.holder,
            lambda held: SourceRunning(f"{which} is running ({held}); stop it, then re-run"),
        ):
            yield

    @contextmanager
    def _answering(self, socket: Path) -> Generator[None, None, None]:
        """A runner directory that has not graduated, held for the run: a pre-host runner takes no lock, so only
        its ``runner.sock`` tells whether it runs."""
        if (held := self.holder(socket)) is not None:
            raise SourceRunning(f"the source is running ({held}); stop it, then re-run")
        yield

    def _source(self, kind: SourceKind, path: Path) -> SourceHost:
        if kind is SourceKind.ARCHIVE:
            return SourceHost(kind, path, path, None)
        if kind is SourceKind.UNGRADUATED:
            return self._ungraduated(path)
        return self.sources.open_host(path)

    def _ungraduated(self, path: Path) -> SourceHost:
        """A runner directory that has not graduated, read as the host of one it graduates to: its store is
        ``data/runner.db``, its runner's id is the one that store records, and its token is under the variable its
        file names. Once its store is moved aside it carries nothing but its path, which an ingest record names."""
        store, token_env = self.sources.legacy_store(path)
        if not self.files.exists(store):
            return SourceHost(SourceKind.UNGRADUATED, path, store, None, token_env=token_env)
        with self._copy_of(store) as copy:
            named_runners = self.stores.named_runners(copy.url)
            if len(named_runners) != 1:
                raise SourceUnsupported(
                    f"the source store {store} records {len(named_runners)} runner identities "
                    f"({', '.join(named_runners) or 'none'}), not the one a runner before hosts holds"
                )
            [runner_id] = named_runners
            view = self.stores.reads_for(runner_id).runner_view(copy.url)
        return self.sources.graduate(path, runner_id=runner_id, served=view.served_projects)

    def _entry(self, source: SourceHost, runner: str) -> RunnerDeclaration:
        """The moving runner's ``[[runner]]``: the source's, or — for an archive, which carries rows only — this
        host's."""
        declared = source.declared or self.host.declared
        try:
            entry = self.sources.runner(source if source.declared is not None else None, runner)
        except ConfigError as exc:
            if source.kind is SourceKind.UNGRADUATED:
                raise SourceUnsupported(
                    f"the source holds no store at {source.store}, and this host holds no runner {runner} ingested "
                    f"from it: {exc}"
                ) from exc
            if source.declared is None:
                raise SourceUnsupported(
                    f"an archive store carries the runner's rows only, so its [[runner]] and token must already be in "
                    f"this host: {exc}"
                ) from exc
            raise SourceUnsupported(str(exc)) from exc
        if entry.id is None:
            raise SourceUnsupported(f"runner {entry.name} has no id in {declared.config_path}, so the hub holds none")
        if entry.errors:
            raise SourceUnsupported(f"runner {entry.name}'s [[runner]] is refused: {'; '.join(entry.errors)}")
        return entry

    def _ingest(self, source: SourceHost, request: IngestRequest) -> IngestOutcome:
        entry = self._entry(source, request.runner)
        runner_id = entry.id
        assert runner_id is not None
        here = self.host.db_url
        try:
            self.files.store_file(here)
        except NotAStoreFile as exc:
            raise SourceUnsupported(f"this host's store cannot take an ingest: {exc}") from exc
        runner = self.stores.for_runner(runner_id)
        record = runner.latest_host_ingest(here)
        resuming = resumes(
            runner_id in self.stores.named_runners(here),
            record,
            source=str(source.path),
            runner_name=entry.name,
            runner_id=runner_id,
        )
        if not self.files.exists(source.store):
            if resuming:
                return IngestOutcome(runner_id, entry.name, resumed=True)
            raise SourceUnsupported(f"the source holds no store at {source.store}")
        with self._copy_of(source.store) as copy:
            view = runner.runner_view(copy.url)
            if resuming and runner_id not in view.named_runners:
                # Removed from the source already: only the move-aside of an emptied source is left.
                return IngestOutcome(runner_id, entry.name, resumed=True, set_aside=self._set_aside_emptied(source))
            if resuming:
                assert record is not None
                refuse_source_moved(
                    record, view.last_alive_at, runner_name=entry.name, source_store=str(source.store), here=here
                )
            else:
                self._refuse_fresh(source, entry, runner_id, view, copy)
            plan = self._plan(source, entry, request.workspace_id)
            if not resuming:
                offered = self._offered_token(source, entry, runner, copy.url)
                self._refuse_conflicts(source, entry, runner_id, view, plan, offered)
                at = self.clock.now()
                arrival = RunnerArrival(
                    ingest=HostIngest(
                        runner_id=runner_id,
                        source=str(source.path),
                        source_alive_at=view.last_alive_at,
                        ingested_at=at,
                    ),
                    hosting=HostingFact(actor=OPERATOR, door=CLI, at=at),
                    hub_token=self._sealed_here(runner_id, offered) if offered else None,
                )
                try:
                    runner.copy_runner(
                        copy.url,
                        here,
                        workspace_ids=plan.workspace_ids,
                        bound_workspaces=tuple(dict.fromkeys(binding.workspace for binding in entry.bindings)),
                        arrival=arrival,
                    )
                except WorkspacePromptConflict as exc:
                    raise WorkspaceConflict(f"{exc}; nothing was changed") from exc
                _log.info("runner rows ingested", runner_id=runner_id, source=str(source.path))
        _CP_AFTER_COPY.reached()
        self._configure(source, entry, plan)
        _CP_AFTER_CONFIG.reached()
        if source.kind is SourceKind.UNGRADUATED:
            # Its one runner is the whole store, which stays at the schema it ran: it is moved aside, not edited.
            moved = self.files.set_aside(source.store, now=self.clock.now())
        else:
            runner.remove_runner_rows(self.files.store_url(source.store), keep_counters=False, drop_host=True)
            moved = self._set_aside_emptied(source)
        _log.info("runner ingested", runner_id=runner_id, source=str(source.path), resumed=resuming)
        return IngestOutcome(runner_id, entry.name, resumed=resuming, set_aside=moved)

    @contextmanager
    def _copy_of(self, store: Path) -> Generator[_SourceCopy, None, None]:
        """A backup copy of the source ``store`` beside this host's store, migrated to head, removed on leaving."""
        with self.files.copy_of(store, self.host.data_dir) as copy:
            migrations = self.migrations(self.files.store_url(copy))
            current = migrations.current_revision()
            migrations.refuse_below_floor(store=str(store), current=current)
            if current is not None and not migrations.knows_revision(current):
                raise SourceUnsupported(
                    f"the source store {store} is at revision {current}, which this build does not know: upgrade "
                    "blizzard here to a release at least as new as the source's"
                )
            runner_scoped = migrations.reaches(current, _RUNNER_SCOPE_REVISION)
            try:
                migrations.upgrade("head")
            except (MigrationConnectionError, MigrationRefused) as exc:
                raise SourceUnsupported(f"the copy of the source store {store} cannot be migrated: {exc}") from exc
            yield _SourceCopy(self.files.store_url(copy), runner_scoped)

    def _refuse_fresh(
        self, source: SourceHost, entry: RunnerDeclaration, runner_id: str, view: RunnerStoreView, copy: _SourceCopy
    ) -> None:
        """Every refusal a first ingest of the runner earns before anything is written."""
        record = self._hub_record()
        identity = self._host_identity(record)
        standing, reason = standing_of(runner_id, view.tenant_id, record, identity)
        refuse_standing(
            not_held=standing is HostStanding.NOT_HELD,
            tenant_differs=standing is HostStanding.TENANT_DIFFERS,
            reason=reason,
            runner_name=entry.name,
            runner_id=runner_id,
            host_id=identity.host_id,
        )
        refuse_unscoped_source(
            view,
            runner_name=entry.name,
            runner_id=runner_id,
            source_store=str(source.store),
            ungraduated=source.kind is SourceKind.UNGRADUATED,
            runner_scoped=copy.runner_scoped,
            scope_revision=_RUNNER_SCOPE_REVISION,
        )
        refuse_busy(view, runner_name=entry.name)
        if source.declared is not None:
            refuse_declared_here(
                tuple(DeclaredRunner(held.name, held.id) for held in self.host.declared.runners),
                runner_name=entry.name,
                runner_id=runner_id,
                config_path=str(self.host.declared.config_path),
            )

    def _hub_record(self) -> HostRecord:
        hub = self.host.hub_url
        if not self.host.holds_host_token:
            raise HostNotHolding(
                f"this host holds no host token, so it is not registered at its hub: register it with "
                f"`blizzard runner init {self.host.root}`, or add it with `blizzard hub runner-host add <name> "
                f"--hub-url {hub}`"
            )
        try:
            answer = self.hub.record()
        except HubClientError as exc:
            raise HostNotHolding(f"cannot read this host's record at the hub at {hub}: {exc}") from exc
        if isinstance(answer, HostRefused):
            raise HostNotHolding(f"the hub at {hub} refuses this host's record ({answer.status}: {answer.detail})")
        return answer

    def _host_identity(self, record: HostRecord) -> HostIdentity:
        """This host's identity as the hub's ``record`` names it, refused when the host holds another. Only the host's
        own registration records it."""
        held = self.stores.host_identity(self.host.db_url)
        try:
            return adopted(held, record.host_id, record.tenant_id, self.clock.now())
        except HostIdentityAlreadyRecorded as exc:
            raise HostNotHolding(exc.refusal()) from exc

    def _plan(self, source: SourceHost, entry: RunnerDeclaration, workspace_id: str | None) -> _ConfigPlan:
        """The configuration edits the runner brings; an archive's are all made already."""
        if source.declared is None:
            refuse_archive_rename(workspace_id)
            return _ConfigPlan()
        theirs = source.declared
        held = self.records.held()
        workspaces, ids = self._workspace_plan(theirs.workspaces, theirs.root, entry, workspace_id, held)
        declared = {subscription.slug for subscription in held.subscriptions}
        subscription = (
            next((s for s in theirs.subscriptions if s.slug == entry.subscription), None)
            if entry.subscription is not None and entry.subscription not in declared
            else None
        )
        table, files = self._runner_plan(source, entry, ids)
        return _ConfigPlan(
            workspaces=workspaces,
            workspace_ids=ids or None,
            subscription=subscription,
            runner_table=table,
            files=files,
        )

    def _workspace_plan(
        self,
        offered: tuple[DeclaredWorkspace, ...],
        source_root: Path,
        entry: RunnerDeclaration,
        workspace_id: str | None,
        held: HeldRecords,
    ) -> tuple[tuple[DeclaredWorkspace, ...], dict[str, str]]:
        """The workspaces to append and the ids the runner's workspaces take here, beside the ``held`` ones."""
        theirs = {workspace.id: workspace for workspace in offered}
        placements = place_workspaces(
            tuple(dict.fromkeys(binding.workspace for binding in entry.bindings)),
            runner_name=entry.name,
            workspace_id=workspace_id,
            offered={held_id: _shape(workspace) for held_id, workspace in theirs.items()},
            held={workspace.id: _shape(workspace) for workspace in held.workspaces},
            retired=held.retired_workspace_ids,
        )
        appended: list[DeclaredWorkspace] = []
        for placement in placements:
            if placement.appended:
                taken = theirs[placement.name]
                appended.append(
                    replace(
                        taken,
                        id=placement.target,
                        root=taken.effective_root,
                        prompt_file=_absolute(taken.prompt_file, source_root),
                    )
                )
        ids = {placement.name: placement.target for placement in placements if placement.target != placement.name}
        return tuple(appended), ids

    def _runner_plan(
        self, source: SourceHost, entry: RunnerDeclaration, ids: Mapping[str, str]
    ) -> tuple[str, tuple[tuple[Path, Path], ...]]:
        """The source's ``[[runner]]`` text with its bindings renamed and every path key pointing into the source
        rewritten to its copy under this host's ``ingested/<runner-id>/``, and the copies to make."""
        projects = (
            tuple(DeclaredBinding(b.project, ids.get(b.workspace, b.workspace)) for b in entry.bindings)
            if ids
            else None
        )
        located = self.sources.path_keys(source, entry.name)
        copies, files = rebase_path_keys(
            located,
            tuple(located),
            source.declared.root if source.declared is not None else Path(),
            self.host.ingested_dir.relative_to(self.host.root) / _runner_id(entry),
            self.host.ingested_dir / _runner_id(entry),
        )
        return self.sources.carried(source, entry.name, projects=projects, copies=copies), files

    def _offered_token(self, source: SourceHost, entry: RunnerDeclaration, runner: IRunnerBoundStores, url: str) -> str:
        """The token a host-directory source holds for the runner: its sealed row in the copy at ``url``, opened
        under the source's own key, which is never minted; else, for a source from before sealed tokens, its ``.env``
        line. A row that does not open refuses the ingest. An archive offers none: the runner's token must already
        be on this host."""
        if source.declared is None:
            return ""
        root = source.declared.root
        row = runner.sealed_hub_token(url)
        if row is None:
            return self.tokens.held(root, source.token_variable(entry.name))
        for cipher in self.ciphers.source_ciphers(root):
            stored = open_token(cipher, row)
            if stored.state is StoredTokenState.OPENED:
                return stored.value
        raise SourceTokenUnreadable(
            f"the source's sealed hub token for runner {entry.name} does not open under the source's key "
            f"(generation {row.sealed.key_id}): set its token on the source first with `blizzard runner token set "
            f"--runner {entry.name} {root}`, run as the source's service runs; nothing was changed"
        )

    def _held_here(self, runner: IRunnerBoundStores, entry: RunnerDeclaration, variable: str) -> str:
        """The token this host holds for the runner: its sealed row opened under this host's key, else its ``.env``
        line. A row that does not open refuses the ingest."""
        row = runner.sealed_hub_token(self.host.db_url)
        if row is None:
            return self.tokens.held(self.host.root, variable)
        stored = open_token(self.ciphers.cipher(self.host.root), row)
        if stored.state is StoredTokenState.UNREADABLE:
            raise TokenConflict(
                f"runner {entry.name}: {unreadable_token(stored.key_id)}; set it again with "
                f"{token_set_command(entry.name)}, then re-run"
            )
        return stored.value

    def _sealed_here(self, runner_id: str, token: str) -> SealedValue:
        """``token`` sealed under this host's key as the runner's first revision, minting the key if it holds none."""
        try:
            cipher = self.ciphers.sealing_cipher(
                self.host.root, sealed_under=self.stores.sealed_key_ids(self.host.db_url)
            )
        except ConfigError as exc:
            raise TokenConflict(f"{exc}; nothing was changed") from exc
        return seal_token(cipher, runner_id, SecretValue(token))

    def _refuse_conflicts(
        self,
        source: SourceHost,
        entry: RunnerDeclaration,
        runner_id: str,
        view: RunnerStoreView,
        plan: _ConfigPlan,
        offered: str,
    ) -> None:
        """The refusals that need the configuration plan: a held environment two runners would hold, and a token that
        cannot move."""
        refuse_binding_conflict(
            view.held_bindings,
            self.stores.held_bindings(self.host.db_url),
            renamed=plan.workspace_ids or {},
            runner_name=entry.name,
        )
        variable = hub_token_variable(entry.name)
        refuse_token_conflict(
            carries_runner=plan.runner_table is not None,
            offered=offered,
            held_here=self._held_here(self.stores.for_runner(runner_id), entry, variable),
            source_variable=source.token_variable(entry.name),
            variable=variable,
            runner_name=entry.name,
            runner_id=runner_id,
        )

    def _configure(self, source: SourceHost, entry: RunnerDeclaration, plan: _ConfigPlan) -> None:
        """Make each configuration edit not yet made, in the order a crash between any two leaves resumable."""
        root = self.host.root
        for workspace in plan.workspaces:
            if workspace.id not in self.host_file.declared(root, "workspace", "id"):
                self.host_file.append_workspace(root, workspace)
        if plan.subscription is not None and plan.subscription.slug not in self.host_file.declared(
            root, "subscription", "slug"
        ):
            self.host_file.append_subscription(root, plan.subscription)
        if plan.runner_table is not None:
            for located, copied in plan.files:
                self.files.copy_path(located, copied)
            self.files.make_directory(self.host.ingested_dir / _runner_id(entry))
            if entry.name not in self.host_file.declared(root, "runner", "name"):
                self.host_file.append_runner(root, plan.runner_table)
        if source.declared is not None:
            self.tokens.remove(source.declared.root, source.token_variable(entry.name))

    def _set_aside_emptied(self, source: SourceHost) -> tuple[Path, ...]:
        """The source store moved aside whole when no runner is left in it."""
        if not self.files.exists(source.store) or self.stores.named_runners(self.files.store_url(source.store)):
            return ()
        return self.files.set_aside(source.store, now=self.clock.now())


def _shape(workspace: DeclaredWorkspace) -> WorkspaceShape:
    """``workspace``'s shape, its root resolved against the host that declared it."""
    return WorkspaceShape(workspace.effective_root, frozenset(workspace.envs))


def _absolute(prompt_file: str, root: Path) -> str:
    """``prompt_file`` as a path that means the same on another host: a relative one resolved against ``root``, the host
    that declared it."""
    if not prompt_file:
        return ""
    located = Path(prompt_file)
    return str(located if located.is_absolute() else root / located)


def _runner_id(entry: RunnerDeclaration) -> str:
    """The hub-minted id of a runner ``_entry`` admitted, which always states one."""
    assert entry.id is not None
    return entry.id
