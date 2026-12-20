"""The guard every CLI verb that writes the runner store runs under: the host directory held, the store at the
revision this build expects, and no runner's rows foreign to the host."""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass

import click

from winter_fleet.cli.runtime import click_exception_on
from winter_fleet.foundation.roles import dto
from winter_fleet.foundation.store.migrations import (
    MigrationConnectionError,
    RevisionMismatchError,
    StoreBelowFloorError,
)
from winter_fleet.runner.cli.daemon import Door, daemon_holding
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.config_table import ConfigError
from winter_fleet.runner.host_config import HostConfig, RunnerEntry
from winter_fleet.runner.host_layout import HostHeld, HostLayout, hold_host
from winter_fleet.runner.hosting.roster import HostRoster, IReadHostRoster
from winter_fleet.runner.lifecycle.identity_check import ForeignStore, foreign_store_reason, host_store_verdict
from winter_fleet.runner.runtime import ensure_current_revision, reset_command


def resolve_runner(config: HostConfig, runner: str | None, roster: IReadHostRoster) -> RunnerEntry:
    """The runner a stopped-host verb acts on, by :meth:`HostConfig.resolve_runner`'s rule over the store's
    ``roster``. A host with no store file yet, or a store that cannot be read, leaves the rule only the file's
    ``[[runner]]``s."""
    return config.resolve_runner(_tolerated_roster(config, roster), runner)


def _tolerated_roster(config: HostConfig, roster: IReadHostRoster) -> HostRoster | None:
    if not HostLayout(config.root).store_path.exists():
        return None
    try:
        return roster.read()
    except Exception:
        return None


def file_runners(config: RunnerConfig | HostConfig) -> tuple[tuple[str, str], ...]:
    """Each ``[[runner]]`` of ``config``'s host file that carries an id, as (id, name)."""
    if isinstance(config, HostConfig):
        host = config
    else:
        try:
            host = HostConfig.load(config.root, flag_registry=config.flag_registry, strict=config.strict)
        except ConfigError:
            return ()
    return tuple((entry.id, entry.name) for entry in host.runners if entry.id is not None)


@dto
@dataclass(frozen=True)
class StoreVerdict:
    """Whose store a guard found: ``foreign`` when it is not the host's, and the reset command its refusals name."""

    foreign: ForeignStore | None
    reset: str
    #: The file's identified runners, (id, name), a refusal is worded for.
    file_runners: tuple[tuple[str, str], ...] = ()


def store_reason(verdict: StoreVerdict, runner_id: str) -> str | None:
    """Why the store ``verdict`` judged is not ``runner_id``'s, or ``None`` when it is the host's."""
    if verdict.foreign is None:
        return None
    return foreign_store_reason(verdict.foreign, runner_id, verdict.reset)


def store_refusal(verdict: StoreVerdict) -> str | None:
    """The refusal a foreign store earns, worded for the file's first identified runner, else the store's first."""
    if verdict.foreign is None:
        return None
    if verdict.file_runners:
        runner_id, name = verdict.file_runners[0]
        return f"runner {name} ({runner_id}): {store_reason(verdict, runner_id)}"
    return f"the store: {store_reason(verdict, verdict.foreign.named[0])}"


def judge_store(config: RunnerConfig | HostConfig, roster: IReadHostRoster) -> StoreVerdict:
    """Judge the store ``config`` names as the host's or foreign, over its identity rows and hosted runners, read once
    through ``roster``, and the host file's ids."""
    runners = file_runners(config)
    held = roster.read()
    verdict = host_store_verdict(held.named, held.hosted, {runner_id for runner_id, _ in runners})
    return StoreVerdict(foreign=verdict, reset=reset_command(config.root), file_runners=runners)


@contextmanager
def store_write_guard(
    config: RunnerConfig | HostConfig,
    *,
    action: str,
    door: Door,
    roster: IReadHostRoster,
    refuse_foreign: bool,
    held: Callable[[HostHeld], Exception] | None = None,
) -> Generator[StoreVerdict, None, None]:
    """The host directory held while the caller ``action``s, its store current, and the store judged the host's or
    foreign; every refusal is a :class:`click.ClickException` naming ``action``. A foreign store refuses when
    ``refuse_foreign``, else its verdict is yielded for the caller to halt every runner with. A host holding the
    directory raises ``held``'s exception when the caller gives one, else the refusal to stop it first. ``roster`` is
    read once the store is found current."""
    with store_held(config, action=action, door=door, held=held):
        yield judged_store(config, roster, refuse_foreign=refuse_foreign)


@contextmanager
def store_held(
    config: RunnerConfig | HostConfig,
    *,
    action: str,
    door: Door,
    held: Callable[[HostHeld], Exception] | None = None,
) -> Generator[None, None, None]:
    """:func:`store_write_guard`'s hold and revision check alone, for a caller that opens what reads the roster only
    once the store is found current, then judges it through :func:`judged_store` before it writes."""
    layout = HostLayout(config.root)
    with hold_host(
        layout,
        (layout.legacy_socket_path,),
        lambda sock: daemon_holding(sock, door),
        held or (lambda running: click.ClickException(f"{running}, so this cannot {action} — stop it first")),
    ):
        with click_exception_on(RevisionMismatchError, MigrationConnectionError, StoreBelowFloorError):
            ensure_current_revision(config)
        yield


def judged_store(config: RunnerConfig | HostConfig, roster: IReadHostRoster, *, refuse_foreign: bool) -> StoreVerdict:
    """:func:`judge_store`'s verdict, refused when the store is foreign and ``refuse_foreign``."""
    verdict = judge_store(config, roster)
    if refuse_foreign and (refusal := store_refusal(verdict)) is not None:
        raise click.ClickException(refusal)
    return verdict
