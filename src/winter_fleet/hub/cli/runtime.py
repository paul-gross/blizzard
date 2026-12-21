"""``winter-fleet hub init``/``migrate``/``host`` — scaffold, migrate, and become the hub runtime."""

from __future__ import annotations

import signal
import types
from collections.abc import Mapping
from dataclasses import replace
from functools import partial
from importlib.resources import files
from pathlib import Path

import click
from sqlalchemy import Engine

from winter_fleet import __version__
from winter_fleet.cli.host_directory import HostDirectory
from winter_fleet.cli.runtime import (
    bound_port,
    bound_tcp,
    build_early_shutdown_server,
    click_exception_on,
    listening_file_option,
    run_init,
    run_migrate,
)
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.platform_tracing.handle import IPlatformTracing, build_platform_tracing
from winter_fleet.foundation.setting_names import HUB_DIR
from winter_fleet.foundation.settings_record.refusals import SettingsInvalid
from winter_fleet.foundation.store.migrations import RevisionMismatchError, StoreBelowFloorError
from winter_fleet.hub.app import PLATFORM_TRACING_SHUTDOWN_SECONDS, build_hosted_app
from winter_fleet.hub.cli.local_collaborators import HubLocalCollaborators
from winter_fleet.hub.cli.local_command import StoreMoveCommand
from winter_fleet.hub.composition import build_hub_settings, open_hub_store
from winter_fleet.hub.config import ConfigError, HubConfig, bootstrap_document
from winter_fleet.hub.config_keys import HUB_REGISTRY
from winter_fleet.hub.domain.observability.tracing.attributes import (
    PLATFORM_INSTRUMENTATION_SCOPE,
    PLATFORM_INSTRUMENTATION_SCOPE_VERSION,
    resource_attributes,
)
from winter_fleet.hub.domain.runners.version_window import VersionWindow, VersionWindowError, check_own_floor
from winter_fleet.hub.runtime import (
    HubEventLogOpener,
    StoredSettingKeys,
    ensure_current_revision,
    init_environment,
    migrate,
    migration_runner,
)
from winter_fleet.hub.settings.footing import HubSettingsFooting, setting_keys
from winter_fleet.hub.settings.graph import HubSettingsGraph
from winter_fleet.hub.store import MIGRATIONS_DIR
from winter_fleet.hub.store.errors import HubStoreConnections

# The runtime root the dir-taking verbs resolve, highest to lowest: explicit ``--dir``,
# then ``WH_DIR``, then the cwd. Selectable, not shareable: the store is single-writer.
ENV_HUB_DIR = HUB_DIR.envvars
DEFAULT_DIR = "."

_ALLOW_EXTERNAL_DB_HELP = "Proceed even if the config's db_url names a database outside this directory."

_WINDOW_PACKAGE = "winter_fleet.wire"
_WINDOW_FILE = "window.toml"


def packaged_version_window() -> VersionWindow:
    """The version window packaged with the wheel; :class:`VersionWindowError` when the file cannot be read."""
    source = files(_WINDOW_PACKAGE).joinpath(_WINDOW_FILE)
    try:
        text = source.read_text()
    except OSError as error:
        raise VersionWindowError(f"{source}: cannot read the window file: {error}") from error
    return VersionWindow.parse(text, str(source))


@click.command(cls=StoreMoveCommand)
@click.argument("directory", default=DEFAULT_DIR, envvar=ENV_HUB_DIR)
@click.option("--allow-external-db", "allow_external_db", is_flag=True, default=False, help=_ALLOW_EXTERNAL_DB_HELP)
def init(
    directory: str,
    allow_external_db: bool,
    inputs: HubLocalCollaborators,
    open_event_log: HubEventLogOpener,
    stored_setting_keys: StoredSettingKeys,
) -> None:
    """Scaffold config + data dir + a migrated store under DIRECTORY. Idempotent.

    DIRECTORY defaults to $WH_DIR, then the cwd."""
    run_init(
        Path(directory),
        "hub",
        init_environment=partial(
            init_environment,
            allow_external_db=allow_external_db,
            flag_registry=inputs.flag_registry,
            strict=inputs.strict,
            clock=inputs.clock,
            environ=inputs.environ,
            open_event_log=open_event_log,
            stored_setting_keys=stored_setting_keys,
        ),
        migration_runner=partial(migration_runner, clock=inputs.clock),
        config_error=ConfigError,
    )


@click.command("migrate", cls=StoreMoveCommand)
@click.option(
    "--dir", "directory", default=DEFAULT_DIR, envvar=ENV_HUB_DIR, help="Hub runtime directory (overrides $WH_DIR)."
)
@click.option("--down", default=None, help="Reverse migrations down to this revision (e.g. base).")
@click.option("--head", is_flag=True, help="Print this build's hub migration head without opening a store.")
@click.option("--knows", metavar="REV", help="Exit successfully if this build holds REV; print nothing.")
@click.option("--allow-external-db", "allow_external_db", is_flag=True, default=False, help=_ALLOW_EXTERNAL_DB_HELP)
def migrate_cmd(
    directory: str,
    down: str | None,
    head: bool,
    knows: str | None,
    allow_external_db: bool,
    inputs: HubLocalCollaborators,
    open_event_log: HubEventLogOpener,
    stored_setting_keys: StoredSettingKeys,
) -> None:
    """Apply or reverse migrations, or inspect this build's migration tree."""
    run_migrate(
        Path(directory),
        down,
        head=head,
        knows=knows,
        script_location=MIGRATIONS_DIR,
        migrate=partial(
            migrate,
            allow_external_db=allow_external_db,
            flag_registry=inputs.flag_registry,
            strict=inputs.strict,
            clock=inputs.clock,
            environ=inputs.environ,
            open_event_log=open_event_log,
            stored_setting_keys=stored_setting_keys,
        ),
        config_error=ConfigError,
    )


@click.command()
@click.argument("directory", required=False, default=None)
@click.option(
    "--dir",
    "dir_option",
    default=DEFAULT_DIR,
    envvar=ENV_HUB_DIR,
    help="Hub runtime directory (overrides $WH_DIR).",
)
@click.option("--host", "host_", default=None, help="Bind host (overrides config).")
@click.option("--port", type=int, default=None, help="Bind port (overrides config).")
@listening_file_option
@click.option("--allow-external-db", "allow_external_db", is_flag=True, default=False, help=_ALLOW_EXTERNAL_DB_HELP)
@click.pass_context
def host(
    ctx: click.Context,
    directory: str | None,
    dir_option: str,
    host_: str | None,
    port: int | None,
    listening_file: Path | None,
    allow_external_db: bool,
) -> None:
    """Become the hub daemon: HTTP API + SSE + the embedded web app.

    DIRECTORY (positional) and --dir are equivalent — pass one; giving both requires
    they agree. Defaults to $WH_DIR, then the cwd."""
    directory = HostDirectory(directory, dir_option).path
    with click_exception_on(VersionWindowError):
        window = packaged_version_window()
        check_own_floor(__version__, window)
    carrier = HubLocalCollaborators.serving(ctx)
    environ, flag_registry, strict = dict(carrier.environ), carrier.flag_registry, carrier.strict
    with click_exception_on(ConfigError):
        document = HubConfig.read_document(Path(directory))
        config = HubConfig.load(
            Path(directory),
            host=host_,
            port=port,
            allow_external_db=allow_external_db,
            flag_registry=flag_registry,
            strict=strict,
            document=bootstrap_document(document),
            environ=environ,
        )
    with click_exception_on(RevisionMismatchError, StoreBelowFloorError):
        ensure_current_revision(config)
    footing = HubSettingsFooting(
        config.root,
        host_,
        port,
        allow_external_db,
        flag_registry,
        strict,
        HUB_REGISTRY,
        environ,
        config.db_url,
        document,
    )
    clock = carrier.clock
    platform_tracing = build_platform_tracing(
        config.tracing,
        environ,
        resource=resource_attributes(environ, __version__),
        scope=PLATFORM_INSTRUMENTATION_SCOPE,
        scope_version=PLATFORM_INSTRUMENTATION_SCOPE_VERSION,
    )
    try:
        engine, connections = open_hub_store(config.db_url, platform_tracing)
        try:
            settings = build_hub_settings(connections, clock, footing)
            with click_exception_on(ConfigError, SettingsInvalid):
                settings.authoring.seed(setting_keys(HUB_REGISTRY), footing.file_view(document))
                config = footing.resolve(settings.reader.snapshot().entries)
            _serve(config, window, listening_file, settings, clock, engine, connections, platform_tracing, environ)
        finally:
            engine.dispose()
    finally:
        platform_tracing.shutdown(PLATFORM_TRACING_SHUTDOWN_SECONDS)


def _serve(
    config: HubConfig,
    window: VersionWindow,
    listening_file: Path | None,
    settings: HubSettingsGraph,
    clock: IClock,
    engine: Engine,
    connections: HubStoreConnections,
    platform_tracing: IPlatformTracing,
    environ: Mapping[str, str],
) -> None:
    # Bound before anything is built, so every derivation of the port sees the one actually bound.
    with bound_tcp(config.host, config.port) as sock:
        config = replace(config, port=bound_port(sock))
        with click_exception_on(ConfigError):
            app = build_hosted_app(
                config,
                version_window=window,
                settings=settings,
                clock=clock,
                engine=engine,
                connections=connections,
                platform_tracing=platform_tracing,
                environ=environ,
            )
        try:
            click.echo(f"serving the hub on {config.host}:{config.port}")
            server = build_early_shutdown_server(
                app,
                host=config.host,
                port=config.port,
                shutdown_signal=app.state.shutdown,
                listening_file=listening_file,
            )

            # The server re-raises a caught signal through the handler installed before it ran; the
            # default would kill the process, so this one lets `run()` return and the disposal run.
            def _handle_signal(signum: int, frame: types.FrameType | None) -> None:
                server.handle_exit(signum, frame)

            signal.signal(signal.SIGTERM, _handle_signal)
            signal.signal(signal.SIGINT, _handle_signal)
            server.run(sockets=[sock])
        finally:
            # Lifespan normally closes the hosted resources; cover servers that never enter it too.
            app.state.hosted_cleanup.close()
