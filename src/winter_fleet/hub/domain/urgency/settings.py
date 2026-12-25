"""The tenant's settings: one singleton configured record per tenant, keyed by the tenant's id, naming the urgency every
new chunk takes when nothing names another, and the graph work ingested without one lands on.

The settings take show and edit only: a tenant always has its settings, seeded with the tenant, so they are neither
created by an operator nor retired. Every write moves the ``revision`` and appends a ``tenant_settings`` change row,
which names no project and lists the default urgency by slug and the default graph by name.

The default graph is a name, not a reference to a stored graph: a name no graph has had is accepted, and the next ingest
mints the packaged triage graph under it."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime

from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.config import lifecycle
from winter_fleet.hub.domain.config.changes import ChangeContext, ChangeOp, ConfigChange, FieldChange, RecordKind
from winter_fleet.hub.domain.config.errors import ConfigFieldError
from winter_fleet.hub.domain.urgency.model import Urgency, UrgencyId

#: The field the default is written under on the wire and in a diff.
DEFAULT_URGENCY_FIELD = "default_urgency"

#: The field the default graph's name is written under on the wire and in a diff.
DEFAULT_GRAPH_FIELD = "default_graph"

#: The graph ingested work lands on until the setting names another — the packaged triage graph's own name.
DEFAULT_GRAPH_NAME = "default"


def default_graph_name(value: str | None) -> str:
    """The graph name ``value`` sets as the default; ``None`` returns it to :data:`DEFAULT_GRAPH_NAME`. A name is
    refused when it is empty, holds whitespace, or holds a ``:``, which a ``graph:<name>`` target cannot spell."""
    if value is None:
        return DEFAULT_GRAPH_NAME
    if not value or any(c.isspace() for c in value) or ":" in value:
        raise ConfigFieldError(DEFAULT_GRAPH_FIELD, f"{value!r} is not a graph name: no whitespace and no ':'")
    return value


@domain_model
@dataclass(frozen=True)
class TenantSettings:
    """A tenant's settings as stored."""

    tenant_id: str
    default_urgency_id: UrgencyId
    revision: int
    updated_at: datetime
    updated_by: str
    #: The name of the graph work ingested without one lands on.
    default_graph: str = DEFAULT_GRAPH_NAME

    @classmethod
    def seed(
        cls, tenant_id: str, default: Urgency, ctx: ChangeContext, *, at: datetime
    ) -> tuple[TenantSettings, ConfigChange]:
        """A new tenant's settings at revision 1, naming ``default`` and the packaged triage graph's name, with their
        ``create`` change."""
        record = cls(tenant_id, default.urgency_id, 1, at, ctx.actor)
        diff = (
            FieldChange(DEFAULT_URGENCY_FIELD, None, default.slug),
            FieldChange(DEFAULT_GRAPH_FIELD, None, record.default_graph),
        )
        return record, record._change(ctx, ChangeOp.CREATE, diff, at)

    @staticmethod
    def named_default(reference: str | None) -> str:
        """``reference`` — the urgency an edit names as the default — when it names one: the default is never
        cleared, so a ``null`` is refused."""
        if reference is None:
            raise ConfigFieldError(DEFAULT_URGENCY_FIELD, "must not be null")
        return reference

    def require_revision(self, if_match: int | None) -> None:
        """:class:`ConfigRevisionConflict` when ``if_match`` names a revision other than the stored one."""
        lifecycle.require_revision(if_match, self.revision, kind="tenant_settings", key=self.tenant_id)

    def point_at(
        self, default: Urgency, *, held: Urgency, ctx: ChangeContext, if_match: int | None, at: datetime
    ) -> tuple[TenantSettings, ConfigChange] | None:
        """The settings naming ``default`` — a live urgency the caller confirmed under its lock — in place of ``held``,
        the urgency they name now; ``None`` when they already name it. The revision check comes first."""
        return self.edited(default=(default, held), ctx=ctx, if_match=if_match, at=at)

    def edited(
        self,
        *,
        default: tuple[Urgency, Urgency] | None = None,
        default_graph: str | None = None,
        ctx: ChangeContext,
        if_match: int | None,
        at: datetime,
    ) -> tuple[TenantSettings, ConfigChange] | None:
        """The settings with the stated fields changed, in one revision and one change: ``default`` pairs the live
        urgency to name as the default with the one they name now, and ``default_graph`` the graph name; ``None``
        leaves a field. ``None`` when nothing changes. The revision check comes first."""
        self.require_revision(if_match)
        diff: list[FieldChange] = []
        edited = self
        if default is not None and default[0].urgency_id != self.default_urgency_id:
            named, held = default
            edited = replace(edited, default_urgency_id=named.urgency_id)
            diff.append(FieldChange(DEFAULT_URGENCY_FIELD, held.slug, named.slug))
        if default_graph is not None and default_graph != self.default_graph:
            edited = replace(edited, default_graph=default_graph)
            diff.append(FieldChange(DEFAULT_GRAPH_FIELD, self.default_graph, default_graph))
        if not diff:
            return None
        edited = replace(edited, revision=self.revision + 1, updated_at=at, updated_by=ctx.actor)
        return edited, edited._change(ctx, ChangeOp.EDIT, tuple(diff), at)

    def _change(self, ctx: ChangeContext, op: ChangeOp, diff: tuple[FieldChange, ...], at: datetime) -> ConfigChange:
        return ConfigChange.of(ctx, RecordKind.TENANT_SETTINGS, self.tenant_id, self.revision, op, diff, at)
