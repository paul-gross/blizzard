"""``blizzard hub config`` — operator verbs over configuration: the change log, declarative documents, and the
one-shot import of a file-configured hub."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, cast

import click
from pydantic import TypeAdapter

from winter_fleet.cli.refusal import missing_route, refusal_of
from winter_fleet.foundation.setting_names import HUB_DIR
from winter_fleet.hub.cli.command import FleetCommand
from winter_fleet.hub.cli.context import CliContext, RawBody
from winter_fleet.hub.cli.local_collaborators import HubLocalCollaborators
from winter_fleet.hub.cli.local_command import LocalCommand, LocalInputs, load_config
from winter_fleet.hub.cli.project_option import project_option, project_query
from winter_fleet.hub.cli.views import Listing
from winter_fleet.hub.documents import accepted_extensions, codec_for_path
from winter_fleet.wire.config import (
    CONFIG_APPLY_CONFLICT,
    CONFIG_DOCUMENT_INVALID,
    CONFIG_MEDIA_TYPE_UNSUPPORTED,
    ConfigApplyOutcome,
    ConfigApplyResponse,
    ConfigChangesPage,
    ConfigChangeView,
    ConfigDocumentV3WithGraph,
)
from winter_fleet.wire.problem_reading import ProblemReading

if TYPE_CHECKING:
    from winter_fleet.cli.command_root import Area
    from winter_fleet.hub.cli.local_root import GraphShape
    from winter_fleet.hub.cli.local_services import ForgePreflight, LegacyImport

_KINDS = click.Choice(
    [
        "work_source",
        "repository",
        "forge",
        "credential",
        "secret",
        "scope",
        "routine",
        "project",
        "urgency",
        "urgency_order",
        "tenant_settings",
    ]
)


CHANGES_PAGE = TypeAdapter(ConfigChangesPage)
_APPLIED = TypeAdapter(ConfigApplyResponse)
#: The document model an export decodes against.
_DOCUMENT = TypeAdapter(ConfigDocumentV3WithGraph)


class ChangeListing(Listing):
    empty = "no configuration changes yet"

    def line(self, row: ConfigChangeView) -> str:
        fields = ",".join(d.field for d in row.diff)
        tail = f"  {fields}" if fields else ""
        record = row.record_label or row.record_key
        return (
            f"#{row.id}  {row.recorded_at}  {row.actor}  {row.door}  "
            f"{row.record_kind} {record}  r{row.revision}  {row.op}{tail}"
        )


class ApplyListing(Listing):
    empty = "nothing named in the document"

    def line(self, row: ConfigApplyOutcome) -> str:
        fields = ",".join(d.field for d in row.diff)
        tail = f"  {fields}" if fields else ""
        return f"{row.op!s:<9}  {row.kind} {row.key}{tail}"


#: The problem types the hub refuses a document with — each names the entry it stopped at.
_REFUSED = frozenset({CONFIG_APPLY_CONFLICT, CONFIG_MEDIA_TYPE_UNSUPPORTED, CONFIG_DOCUMENT_INVALID})


class ValidationEntry(TypedDict):
    loc: NotRequired[list[object]]
    line: NotRequired[int | None]
    column: int
    msg: str


def _refusal(reading: ProblemReading) -> str:
    """The hub's refusal, each entry of an invalid document located by its path inside the document
    (``work_sources.1.provider: …``)."""
    if reading.type == CONFIG_DOCUMENT_INVALID:
        errors = reading.members.get("errors", reading.detail)
        lines: list[str] = []
        if isinstance(errors, list):
            for entry in cast(list[ValidationEntry], errors):
                where = ".".join(str(part) for part in entry.get("loc", [])[1:])
                at = f" (line {entry.get('line')}, column {entry['column']})" if entry.get("line") is not None else ""
                lines.append(f"{where}: {entry['msg']}{at}" if where else f"{entry['msg']}{at}")
        if lines:
            return "; ".join(lines)
    return reading.message or str(reading.type)


@click.group("config")
def config_group() -> None:
    """Read, export, and apply the tenant's configuration."""


@config_group.command("changes", cls=FleetCommand)
@click.option("--kind", "kind", type=_KINDS, default=None, help="Only changes to this kind of record.")
@click.option(
    "--key",
    "key",
    default=None,
    help=(
        "Only changes to the record with this name; a project, repository or work source, by its id or slug; an "
        "urgency by its id."
    ),
)
@click.option(
    "--all", "everything", is_flag=True, default=False, help="Print every change rather than the newest page."
)
@project_option(required_by_hub=False)
def config_changes(cli: CliContext, kind: str | None, key: str | None, everything: bool, project: str | None) -> None:
    """List configuration changes newest first — who changed which record, through which door, and what.

    Shows the newest page unless --all. A secret's value never appears."""
    params = {k: v for k, v in (("record_kind", kind), ("record_key", key)) if v is not None} | project_query(project)
    rows, _ = cli.get_before_pages(
        "/api/config/changes",
        "GET /config/changes",
        page=CHANGES_PAGE,
        rows=lambda p: p.changes,
        key="changes",
        params=params,
        want=None,
        first_page_only=not everything,
    )
    cli.show({"changes": [raw for raw, _ in rows]}, ChangeListing([row for _, row in rows]))


@config_group.command("apply", cls=FleetCommand)
@click.argument("file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--dry-run", "dry_run", is_flag=True, default=False, help="Show what would change and write nothing.")
def config_apply(cli: CliContext, file: Path, dry_run: bool) -> None:
    """Apply the declarative document FILE (.yaml, .yml, .json or .toml) in one transaction.

    Creates, edits or enables declared records; omitted records stay unchanged. A refusal writes nothing.
    --dry-run prints the outcome without writing.
    See the config documents guide, https://github.com/c5xlabs/winter-fleet/blob/master/docs/deployment/config-documents.md."""
    codec = codec_for_path(file)
    if codec is None:
        raise click.UsageError(f"{file.name}: unknown extension; use one of {', '.join(accepted_extensions())}")
    body = RawBody(content=file.read_bytes(), media_type=codec.media_types[0])
    resp = cli.send(
        "post",
        "/api/config/apply",
        raw_body=body,
        params={"dry_run": "true"} if dry_run else None,
    )
    refusal = refusal_of(resp)
    if refusal.type in _REFUSED:
        raise click.ClickException(_refusal(refusal))
    cli.check(resp, "POST /config/apply")
    raw, applied = cli.decode(resp, _APPLIED, "POST /config/apply")
    cli.show(raw, ApplyListing(applied.outcomes))


@config_group.command("export", cls=FleetCommand)
@click.option(
    "--version",
    type=click.Choice(["1", "2", "3"]),
    default="3",
    show_default=True,
    help="Configuration document version to print.",
)
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["yaml", "json"]),
    default="yaml",
    show_default=True,
    help="The document format to print.",
)
def config_export(cli: CliContext, fmt: str, version: str) -> None:
    """Print every active work source, repository and secret name as a document that applies back unchanged.

    Retired records are left out, since applying one would enable it. The hub exports version 3 only, which declares
    credentials and names the one each work source and repository acts with, and refuses versions 1 and 2."""
    codec = codec_for_path(f"export.{fmt}")
    assert codec is not None
    resp = cli.send("get", "/api/config/export/complete", params={"version": version})
    # An older hub offers only the routes of its release, the fuller first.
    for path in ("/api/config/export/full", "/api/config/export"):
        if not missing_route(resp):
            break
        resp = cli.send("get", path, params={"version": version})
    refusal = refusal_of(resp)
    if refusal.type in _REFUSED:
        raise click.ClickException(_refusal(refusal))
    cli.check(resp, "GET /config/export")
    document, _ = cli.decode(resp, _DOCUMENT, "GET /config/export")
    click.echo(codec.encode(document).decode("utf-8"), nl=False)


def _import_legacy_preconditions(inputs: HubLocalCollaborators, params: dict[str, Any]) -> LocalInputs:
    """The hub key's existence checked before anything is built, then the legacy keys read — both before the store."""
    from winter_fleet.foundation.registry.interface import port
    from winter_fleet.foundation.registry.scopes import supply
    from winter_fleet.hub.config import read_legacy_keys
    from winter_fleet.hub.domain.config.legacy_keys import LegacyKeys
    from winter_fleet.hub.secrets import require_hub_key

    config = load_config(inputs, params.pop("directory"))
    require_hub_key(inputs.environ, data_dir=config.data_dir)
    legacy = read_legacy_keys(config.config_path, inputs.environ, strict=config.strict)
    return LocalInputs(config, (supply(port(LegacyKeys), legacy),))


def _import_legacy_graph() -> GraphShape:
    from winter_fleet.hub.cli.local_root import StoreBacked, import_tenants

    return StoreBacked(import_tenants)


def _import_legacy_areas() -> list[Area]:
    from winter_fleet.hub.cli.local_wiring import register_import_legacy

    return [register_import_legacy]


def _import_legacy_collaborators() -> dict[str, type[object]]:
    from winter_fleet.hub.cli.local_services import LegacyImport

    return {"importer": LegacyImport}


def _import_legacy_refusals() -> tuple[type[Exception], ...]:
    from winter_fleet.hub.config import ConfigError
    from winter_fleet.hub.domain.config.carry_over import LegacyImportRefused

    return (ConfigError, LegacyImportRefused)


@config_group.command(
    "import-legacy",
    cls=LocalCommand,
    graph=_import_legacy_graph,
    areas=_import_legacy_areas,
    collaborators=_import_legacy_collaborators,
    prepare=_import_legacy_preconditions,
    refusals=_import_legacy_refusals,
)
@click.option(
    "--dir",
    "directory",
    default=".",
    envvar=HUB_DIR.envvars,
    help="Hub runtime directory (overrides $WH_DIR).",
)
@click.option(
    "--tenant",
    "tenant",
    default=None,
    metavar="TENANT_ID",
    help="The tenant to import into, by id; required when the hub holds several.",
)
def config_import_legacy(importer: LegacyImport, tenant: str | None) -> None:
    """Carry this hub's [[work_source]] blocks and WH_FORGE_* variables into records — offline, on the hub host.

    Runs once, in one transaction, against a migrated store and an existing hub key, writing into the hub's
    only tenant or the one --tenant names. A record the tenant already holds is skipped, never overwritten;
    any refusal writes nothing. A second run writes nothing."""
    from winter_fleet.hub.domain.config.carry_over import ImportStatus
    from winter_fleet.hub.tenancy import TenantId

    result = importer.run(tenant=TenantId(tenant) if tenant is not None else None)
    if result.status is ImportStatus.ALREADY_IMPORTED:
        click.echo("the legacy configuration was already imported; nothing written")
        return
    if result.status is ImportStatus.NOTHING_TO_IMPORT:
        click.echo("no legacy configuration keys present; nothing written")
        return
    for outcome in result.outcomes:
        click.echo(f"{'created' if outcome.created else 'skipped':<8}  {outcome.kind.value} {outcome.key}")
    click.echo("imported the legacy configuration; remove its keys, then restart the hub")


def _check_forges_preconditions(inputs: HubLocalCollaborators, params: dict[str, Any]) -> LocalInputs:
    """A store that is not there refused before anything would create it."""
    from winter_fleet.hub.cli.local_services import require_store

    config = load_config(inputs, params.pop("directory"), allow_external_db=params.pop("allow_external_db"))
    require_store(config)
    return LocalInputs(config)


def _check_forges_graph() -> GraphShape:
    from winter_fleet.hub.cli.local_root import SelectedArea

    return SelectedArea()


def _check_forges_areas() -> list[Area]:
    from winter_fleet.hub.cli.local_wiring import register_check_forges

    return [register_check_forges]


def _check_forges_collaborators() -> dict[str, type[object]]:
    from winter_fleet.hub.cli.local_services import ForgePreflight

    return {"preflight": ForgePreflight}


def _check_forges_refusals() -> tuple[type[Exception], ...]:
    from winter_fleet.hub.config import ConfigError

    return (ConfigError,)


@config_group.command("check")
@click.option(
    "--dir",
    "directory",
    default=".",
    envvar=HUB_DIR.envvars,
    help="Hub runtime directory (overrides $WH_DIR).",
)
@click.option(
    "--allow-external-db",
    "allow_external_db",
    is_flag=True,
    default=False,
    help="Accept a config whose db_url names a database outside this directory.",
)
@click.pass_context
def config_check(ctx: click.Context, directory: str, allow_external_db: bool) -> None:
    """Check every key the hub's configuration file holds, as the hub validates them when it loads — offline and
    read-only.

    Opens no store, binds no listener and writes nothing, so it is safe beside a running hub or before starting a
    stopped one. A key the store owns once seeded is checked as the file holds it, though a running hub takes the
    store's value in its place. Exits 1 naming the problem when any key is refused."""
    from winter_fleet.hub.config import ConfigError, HubConfig

    carrier = HubLocalCollaborators.offline(ctx)
    root = Path(directory)
    try:
        document = HubConfig.read_document(root)
        config = HubConfig.load(
            root,
            allow_external_db=allow_external_db,
            flag_registry=carrier.flag_registry,
            strict=carrier.strict,
            document=document,
            environ=dict(carrier.environ),
        )
    except (ConfigError, ValueError) as exc:
        # A value the hub cannot even parse (``port = "x"``) surfaces as a bare ValueError.
        raise click.ClickException(str(exc)) from exc
    click.echo(f"{config.root}: the hub configuration is valid")


@config_group.command(
    "check-forges",
    cls=LocalCommand,
    graph=_check_forges_graph,
    areas=_check_forges_areas,
    collaborators=_check_forges_collaborators,
    prepare=_check_forges_preconditions,
    refusals=_check_forges_refusals,
)
@click.option(
    "--dir",
    "directory",
    default=".",
    envvar=HUB_DIR.envvars,
    help="Hub runtime directory (overrides $WH_DIR).",
)
@click.option(
    "--allow-external-db",
    "allow_external_db",
    is_flag=True,
    default=False,
    help="Proceed even if the config's db_url names a database outside this directory.",
)
def config_check_forges(preflight: ForgePreflight) -> None:
    """Name every record the forge migration would refuse — offline, read-only, while the hub serves.

    Reads the store's address columns directly, so run it from the build you are about to install against the store
    the current hub still serves. Exits 1 when it names any record, so a deploy script can gate on it."""
    check = preflight.run()
    if check.carried_over:
        click.echo("the store is already carried over to forges; nothing left to carry")
        return
    for tenant in check.tenants:
        for refusal in tenant.refusals:
            click.echo(
                f"tenant {tenant.tenant_name} ({tenant.tenant_id})  {refusal.case.value}  "
                f"{refusal.subject} {', '.join(refusal.slugs)}: {refusal.reason}"
            )
    if not check.refused:
        click.echo("no record the forge migration would refuse")
        return
    raise SystemExit(1)
