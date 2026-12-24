"""The inputs a production root reads and hands to each daemon's config loader, read once for the suite, and the
loaders, runtimes, and apps built over them — so no test reads the packaged registry itself. Every in-process read is
strict, as the suite's spawned daemons are through the environment."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, Final
from weakref import WeakKeyDictionary

import httpx2
from click.testing import CliRunner, Result
from fastapi import FastAPI
from sqlalchemy import StaticPool, create_engine, event
from sqlalchemy.engine import Engine

from tests.support.registry_overrides import replacing, replacing_per_runner
from tests.support.runner_fakes import SqlAlchemyRunnerStore
from winter_fleet.cli.config_inputs import packaged_flag_registry
from winter_fleet.foundation.clock import IClock, SystemClock, resolve_clock
from winter_fleet.foundation.config_keys import ConfigRegistry
from winter_fleet.foundation.flags import FlagRegistry, Flags, resolve_flags
from winter_fleet.foundation.store.engine import set_sqlite_pragmas
from winter_fleet.foundation.store.migrations import MigrationRunner
from winter_fleet.hub import app as hub_app
from winter_fleet.hub import runtime as hub_runtime
from winter_fleet.hub.cli import hub as hub_group
from winter_fleet.hub.cli.local_collaborators import HubLocalCollaborators
from winter_fleet.hub.cli.local_root import event_log_opener, stored_setting_keys_reader
from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.domain.runners.version_window import VersionWindow
from winter_fleet.runner import app as runner_app
from winter_fleet.runner import runtime as runner_runtime
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.harness.binding_selection import BindingSelection, IVersionProbe, select_bindings
from winter_fleet.runner.harness.wiring import harness_families
from winter_fleet.runner.host_config import HostConfig
from winter_fleet.runner.host_file import write_scaffold
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.loop.mode import LoopMode
from winter_fleet.runner.store.runner_bound import RunnerStoreBinding
from winter_fleet.runner.store.schema import metadata as runner_metadata
from winter_fleet.wire.auth import IDP_DISABLED

#: The registry packaged with the wheel, as every root reads it.
FLAG_REGISTRY: Final = packaged_flag_registry()
#: Each daemon's flags at the packaged defaults, with no overrides.
HUB_FLAGS: Final[Flags] = resolve_flags(FLAG_REGISTRY, "hub", {}).flags
RUNNER_FLAGS: Final[Flags] = resolve_flags(FLAG_REGISTRY, "runner", {}).flags
#: The version window the suite's hubs run under: a floor below the handshake, so a runner the test registers without
#: a reported version is admitted.
VERSION_WINDOW: Final[VersionWindow] = VersionWindow(floor="0.2", opening=None)
#: Whether the suite's in-process config reads are strict.
STRICT: Final = True
_HOSTED_ENGINES: WeakKeyDictionary[FastAPI, Engine] = WeakKeyDictionary()


def hub_local_inputs(environ: Mapping[str, str] | None = None, *, clock: IClock | None = None) -> HubLocalCollaborators:
    """The carrier a test hands a hub local verb: the suite's config inputs over ``environ``, else this process's."""
    chosen = clock or SystemClock()
    return HubLocalCollaborators(
        environ=dict(os.environ) if environ is None else environ,
        flag_registry=FLAG_REGISTRY,
        strict=STRICT,
        clock_of=lambda: chosen,
    )


def run_hub_verb(argv: list[str], *, environ: Mapping[str, str] | None = None) -> Result:
    """``blizzard hub <argv>`` with the suite's inputs over ``environ``."""
    return CliRunner().invoke(hub_group, argv, obj=hub_local_inputs(environ))


def hosted_engine(app: FastAPI) -> Engine:
    """The engine borrowed by a hosted app built by this test root."""
    return _HOSTED_ENGINES[app]


def load_hub_config(
    root: Path,
    *,
    host: str | None = None,
    port: int | None = None,
    allow_external_db: bool = False,
    flag_registry: FlagRegistry = FLAG_REGISTRY,
    strict: bool = STRICT,
    key_registry: ConfigRegistry | None = None,
) -> HubConfig:
    """:meth:`HubConfig.load` with the suite's inputs."""
    return HubConfig.load(
        root,
        host=host,
        port=port,
        allow_external_db=allow_external_db,
        flag_registry=flag_registry,
        strict=strict,
        key_registry=key_registry,
    )


def load_host_config(
    root: Path,
    *,
    host: str | None = None,
    port: int | None = None,
    loop: LoopMode | None = None,
    flag_registry: FlagRegistry = FLAG_REGISTRY,
    strict: bool = STRICT,
    key_registry: ConfigRegistry | None = None,
) -> HostConfig:
    """:meth:`HostConfig.load` with the suite's inputs."""
    return HostConfig.load(
        root, host=host, port=port, loop=loop, flag_registry=flag_registry, strict=strict, key_registry=key_registry
    )


def load_host_config_for_store(root: Path, *, host: str | None = None, port: int | None = None) -> HostConfig:
    """:meth:`HostConfig.load_for_store` with the suite's inputs."""
    return HostConfig.load_for_store(root, host=host, port=port, flag_registry=FLAG_REGISTRY, strict=STRICT)


def hub_migration_runner(config: HubConfig) -> MigrationRunner:
    """The hub's migration runner over ``config``'s store, on the system clock."""
    return hub_runtime.migration_runner(config, SystemClock())


def hub_runtime_of(root: Path, *, allow_external_db: bool = False) -> hub_runtime.Runtime:
    """The hub runtime at ``root`` with the suite's inputs."""
    inputs = hub_local_inputs()
    return hub_runtime.Runtime(
        root,
        inputs.clock,
        allow_external_db,
        environ=inputs.environ,
        open_event_log=event_log_opener(inputs),
        stored_setting_keys=stored_setting_keys_reader(),
        flag_registry=FLAG_REGISTRY,
        strict=STRICT,
    )


def init_hub(root: Path, *, allow_external_db: bool = False) -> HubConfig:
    """:func:`winter_fleet.hub.runtime.init_environment` with the suite's inputs."""
    inputs = hub_local_inputs()
    return hub_runtime.init_environment(
        root,
        allow_external_db=allow_external_db,
        flag_registry=FLAG_REGISTRY,
        strict=STRICT,
        clock=inputs.clock,
        environ=inputs.environ,
        open_event_log=event_log_opener(inputs),
        stored_setting_keys=stored_setting_keys_reader(),
    )


def migrate_hub(root: Path, *, down: str | None = None, allow_external_db: bool = False) -> None:
    """:func:`winter_fleet.hub.runtime.migrate` with the suite's inputs."""
    inputs = hub_local_inputs()
    hub_runtime.migrate(
        root,
        down=down,
        allow_external_db=allow_external_db,
        flag_registry=FLAG_REGISTRY,
        strict=STRICT,
        clock=inputs.clock,
        environ=inputs.environ,
        open_event_log=event_log_opener(inputs),
        stored_setting_keys=stored_setting_keys_reader(),
    )


class FakeVersionProbe:
    """An :class:`IVersionProbe` reporting ``version`` for every binary, or no binary at all when ``None``."""

    def __init__(self, version: str | None = None) -> None:
        self.version = version

    def binary_present(self, binary: str) -> bool:
        return self.version is not None

    def observe_version(self, binary: str) -> str | None:
        return self.version


def selector_over(versions: IVersionProbe | None = None) -> Callable[[RunnerConfig], BindingSelection]:
    """The per-runner bindings selector over ``versions`` (no binary present by default, so each family's first),
    in place of the one a production root builds from the machine's PATH."""
    probe = versions or FakeVersionProbe()
    return lambda config: select_bindings(
        harness_families(), {section.harness_id: section for section in config.harness_sections}, probe
    )


def host_runtime_of(
    root: Path,
    *,
    hub_url: str | None = None,
    projects: tuple[str, ...] | None = None,
    holder: Callable[[Path], str | None] | None = None,
    migrations: Callable[[str], MigrationRunner] = runner_runtime.runner_store_migrations,
) -> runner_runtime.Runtime:
    """The host runtime at ``root`` with the suite's inputs; ``holder`` defaults to the runtime's own."""
    if holder is None:
        return runner_runtime.Runtime(
            root, hub_url=hub_url, projects=projects, flag_registry=FLAG_REGISTRY, strict=STRICT, migrations=migrations
        )
    return runner_runtime.Runtime(
        root,
        hub_url=hub_url,
        projects=projects,
        holder=holder,
        flag_registry=FLAG_REGISTRY,
        strict=STRICT,
        migrations=migrations,
    )


def init_host(
    root: Path,
    *,
    hub_url: str | None = None,
    projects: tuple[str, ...] | None = None,
    holder: Callable[[Path], str | None] | None = None,
    versions: IVersionProbe | None = None,
    db_url: str | None = None,
) -> HostConfig:
    """:func:`winter_fleet.runner.runtime.init_environment` with the suite's inputs; ``versions`` is what the runners'
    binaries report. ``db_url`` puts the host's store there, in a host file scaffolded ahead of ``init``."""
    if db_url is not None:
        layout = HostLayout(root.resolve())
        scaffold = HostConfig.scaffold(layout.root, hub_url=hub_url, projects=projects)
        write_scaffold(layout, replace(scaffold, db_url=db_url).to_toml())
    return host_runtime_of(root, hub_url=hub_url, projects=projects, holder=holder).init(selector_over(versions))


def migrate_host(root: Path, *, down: str | None = None) -> None:
    """:func:`winter_fleet.runner.runtime.migrate` with the suite's inputs."""
    host_runtime_of(root).migrate(down=down)


def create_hub_app(config: HubConfig, **kwargs: Any) -> FastAPI:
    """:func:`winter_fleet.hub.app.create_app`."""
    return hub_app.create_app(config, **kwargs)


def create_runner_app(
    config: Any,
    *,
    store: SqlAlchemyRunnerStore | None = None,
    services: Mapping[Any, object] | None = None,
    runner_services: Mapping[Any, Mapping[str, object]] | None = None,
    **kwargs: Any,
) -> FastAPI:
    """:func:`winter_fleet.runner.app.create_app`, its flags the packaged defaults unless ``flags`` is given, its stores
    over ``store``'s engine — over :func:`in_memory_runner_engine` when handed no ``store``, ``engine`` or
    ``host_resolver``, its hub one without sign-in unless ``hub_http_client`` is given — each runner's bound as ``store`` is if bound, each of ``services`` replacing the
    registration of the key it is mapped from in the host-free graph, and each of ``runner_services`` replacing it
    with each runner's own by id, beside ``overrides``'s replacements."""
    if kwargs.get("flags") is None:
        kwargs["flags"] = RUNNER_FLAGS
    if kwargs.get("hub_http_client") is None and kwargs.get("host_resolver") is None:
        kwargs["hub_http_client"] = hub_without_sign_in()
    if store is not None:
        kwargs["engine"] = store.engine
        bound = store.connections.runner_id
        if bound is not None:
            services = {RunnerStoreBinding: RunnerStoreBinding(bound), **(services or {})}
    elif kwargs.get("engine") is None and kwargs.get("host_resolver") is None:
        kwargs["engine"] = in_memory_runner_engine()
    if services:
        kwargs["overrides"] = replacing(services, then=kwargs.get("overrides"))
    if runner_services:
        kwargs["overrides"] = replacing_per_runner(runner_services, then=kwargs.get("overrides"))
    return runner_app.create_app(config, **kwargs)


def hub_without_sign_in() -> httpx2.Client:
    """An app hub client whose hub says it has no sign-in, so the human lane is open; no request leaves the process."""
    return httpx2.Client(
        transport=httpx2.MockTransport(lambda _request: httpx2.Response(404, json={"type": IDP_DISABLED})),
        base_url="http://hub-without-sign-in.invalid",
    )


def in_memory_runner_engine() -> Engine:
    """An engine over one in-memory sqlite connection every thread shares, the runner schema created on it: a plain
    ``sqlite://`` engine would give each thread its own empty database, and a test client serves from another."""
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    event.listen(engine, "connect", set_sqlite_pragmas)
    runner_metadata.create_all(engine)
    return engine


def export_hub_app() -> FastAPI:
    """:func:`winter_fleet.hub.app.create_app_for_export` over the packaged registry."""
    return hub_app.create_app_for_export(FLAG_REGISTRY)


def export_runner_app() -> FastAPI:
    """:func:`winter_fleet.runner.app.create_app_for_export` over the packaged registry."""
    return runner_app.create_app_for_export(FLAG_REGISTRY)


def build_hosted_hub_app(config: HubConfig, **kwargs: Any) -> FastAPI:
    """:func:`winter_fleet.hub.app.build_hosted_app`, its version window the packaged one unless ``version_window`` is
    given."""
    kwargs.setdefault("version_window", VERSION_WINDOW)
    kwargs.setdefault("environ", os.environ)
    kwargs.setdefault("clock", resolve_clock(os.environ))
    from contextlib import ExitStack

    from winter_fleet import __version__
    from winter_fleet.foundation.platform_tracing.handle import build_platform_tracing
    from winter_fleet.hub.composition import open_hub_store
    from winter_fleet.hub.domain.observability.tracing.attributes import (
        PLATFORM_INSTRUMENTATION_SCOPE,
        PLATFORM_INSTRUMENTATION_SCOPE_VERSION,
        resource_attributes,
    )

    with ExitStack() as cleanup:
        tracing = kwargs.get("platform_tracing")
        if tracing is None:
            tracing = build_platform_tracing(
                config.tracing,
                os.environ,
                resource=resource_attributes(os.environ, __version__),
                scope=PLATFORM_INSTRUMENTATION_SCOPE,
                scope_version=PLATFORM_INSTRUMENTATION_SCOPE_VERSION,
            )
            cleanup.callback(tracing.shutdown, hub_app.PLATFORM_TRACING_SHUTDOWN_SECONDS)
        if "engine" not in kwargs:
            engine, connections = open_hub_store(config.db_url, tracing)
            cleanup.callback(engine.dispose)
            kwargs.update(engine=engine, connections=connections)
        kwargs["platform_tracing"] = tracing
        app = hub_app.build_hosted_app(config, **kwargs)
        _HOSTED_ENGINES[app] = kwargs["engine"]
        cleanup.callback(app.state.hosted_cleanup.close)
        app.state.hosted_cleanup = cleanup.pop_all()
        return app
