"""``blizzard hub settings`` — the tenant's settings, read and written a key at a time: ``get [KEY]``,
``set KEY VALUE``, ``unset KEY`` and ``changes``."""

from __future__ import annotations

import click
from pydantic import TypeAdapter

from winter_fleet.cli.get_group import GetGroup
from winter_fleet.hub.cli.command import FleetCommand
from winter_fleet.hub.cli.config import CHANGES_PAGE, ChangeListing
from winter_fleet.hub.cli.context import CliContext
from winter_fleet.wire.graph import GraphSummaryView
from winter_fleet.wire.urgency import SettingsView

#: The keys the configuration document spells under ``settings``.
_DEFAULT_URGENCY = "default_urgency"
_DEFAULT_GRAPH = "default_graph"
_KEYS = (_DEFAULT_URGENCY, _DEFAULT_GRAPH)

_SETTINGS = TypeAdapter(SettingsView)
_GRAPHS = TypeAdapter(list[GraphSummaryView])


@click.group("settings", cls=GetGroup)
def settings_group() -> None:
    """Read or change the tenant's settings, a key at a time."""


def _known(key: str) -> str:
    if key not in _KEYS:
        raise click.UsageError(f"unknown setting {key!r}; the settings are: {', '.join(_KEYS)}")
    return key


def _value(settings: SettingsView, key: str) -> str:
    """KEY's value as the configuration document spells it; ``-`` for a ``default_graph`` an older hub omits."""
    if key == _DEFAULT_GRAPH:
        return settings.default_graph or "-"
    return settings.default_urgency.slug


def _landing(cli: CliContext, name: str) -> str | None:
    """What the next ingest does with ``name`` when no enabled graph has it: mints the packaged triage graph under it,
    or refuses while every graph of it is retired; ``None`` when an enabled graph of it stands."""
    _, graphs = cli.decode(cli.get("/api/graphs", "GET /graphs"), _GRAPHS, "GET /graphs")
    named = [g for g in graphs if g.name == name]
    if not named:
        return f"no graph is named {name} yet: the next ingest mints the packaged triage graph under that name"
    if all(g.retired for g in named):
        return f"every graph named {name} is retired: ingest is refused until one is enabled or the setting changes"
    return None


def _record(settings: SettingsView) -> tuple[str, str]:
    return f"revision {settings.revision}", f"updated {settings.updated_at} by {settings.updated_by}"


def _show_key(cli: CliContext, settings: SettingsView, key: str) -> None:
    cli.show_lines({"key": key, "value": _value(settings, key)}, f"{key} {_value(settings, key)}")


@settings_group.command("get", cls=FleetCommand)
@click.argument("key", required=False, metavar="[KEY]")
def settings_get(cli: CliContext, key: str | None) -> None:
    """Print every tenant setting, or the row of KEY. `default_urgency` is what every new chunk takes when nothing
    names another; `default_graph` names the graph work ingested without one lands on."""
    if key is not None:
        _known(key)
    raw, settings = cli.decode(cli.get("/api/settings", "GET /settings"), _SETTINGS, "GET /settings")
    if key is not None:
        _show_key(cli, settings, key)
        return
    cli.show_lines(raw, *(f"{k} {_value(settings, k)}" for k in _KEYS), *_record(settings))


@settings_group.command("set", cls=FleetCommand)
@click.argument("key")
@click.argument("value")
def settings_set(cli: CliContext, key: str, value: str) -> None:
    """Set KEY to VALUE. No chunk moves; a new default decides only what is minted from then on. `default_graph` takes
    any graph name: when no graph has it yet, the next ingest mints the packaged triage graph under it."""
    _known(key)
    _write(cli, key, value)


def _write(cli: CliContext, key: str, value: str | None) -> None:
    _, current = cli.decode(cli.get("/api/settings", "GET /settings"), _SETTINGS, "GET /settings")
    resp = cli.patch("/api/settings", "PATCH /settings", json_body={key: value}, if_match=current.revision, door=True)
    _, settings = cli.decode(resp, _SETTINGS, "PATCH /settings")
    landing = None
    if key == _DEFAULT_GRAPH and settings.default_graph is not None and not cli.as_json:
        landing = _landing(cli, settings.default_graph)
    value = _value(settings, key)
    cli.show_lines({"key": key, "value": value}, f"{key} {value}", *([] if landing is None else [landing]))


@settings_group.command("unset", cls=FleetCommand)
@click.argument("key")
def settings_unset(cli: CliContext, key: str) -> None:
    """Return KEY to its default: `default_graph` to `default`. `default_urgency` has none to return to, and is
    refused."""
    _known(key)
    if key == _DEFAULT_URGENCY:
        raise click.UsageError(
            f"{key} has no default to return to: every new chunk needs a live default urgency; use `set {key} SLUG`"
        )
    _write(cli, key, None)


@settings_group.command("changes", cls=FleetCommand)
@click.option(
    "--all", "everything", is_flag=True, default=False, help="Print every change rather than the newest page."
)
def settings_changes(cli: CliContext, everything: bool) -> None:
    """List the tenant settings' changes newest first — the rows `config changes --kind tenant_settings` prints."""
    rows, _ = cli.get_before_pages(
        "/api/config/changes",
        "GET /config/changes",
        page=CHANGES_PAGE,
        rows=lambda p: p.changes,
        key="changes",
        params={"record_kind": "tenant_settings"},
        want=None,
        first_page_only=not everything,
    )
    cli.show({"changes": [raw for raw, _ in rows]}, ChangeListing([row for _, row in rows]))
