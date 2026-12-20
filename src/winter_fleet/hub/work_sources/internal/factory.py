"""Builds the hub's work source registry over the stored records.

Each source's adapter sends over the tenant's one work-source client, authenticated per request by the authorization of
the credential its record acts with. The family reveals nothing: it asks its own :class:`IWorkSourceAuthorizations`.
A ``provider -> entry`` map selects the adapter; confined to ``internal/`` (``bzh:dependency-inversion``).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import httpx2

from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.domain.config.credentials import (
    CredentialUnavailable,
    IReadCredentialRepository,
    resolve_credential,
)
from winter_fleet.hub.domain.config.forges import ConfiguredForge, IReadForgeRepository
from winter_fleet.hub.domain.config.work_sources import ConfiguredWorkSource, IReadWorkSourceRepository
from winter_fleet.hub.domain.garden.proposals.resolution import GardenProposalDeliveryResolution
from winter_fleet.hub.domain.kernel.forge_refusals import ForgeAccessUnavailable, ForgeMintRefused
from winter_fleet.hub.domain.work_items.editing import WorkItemEditService
from winter_fleet.hub.domain.work_items.ports import IReadWorkItemRepository
from winter_fleet.hub.live_config import ConfigObjectCache
from winter_fleet.hub.work_sources.authorizations import IWorkSourceAuthorization, IWorkSourceAuthorizations
from winter_fleet.hub.work_sources.held_reads import HeldReads, IHoldableWorkSource
from winter_fleet.hub.work_sources.internal.client import WorkSourceClient
from winter_fleet.hub.work_sources.internal.github_work_source import GitHubWorkSource
from winter_fleet.hub.work_sources.internal.hub_work_source import HubWorkSource
from winter_fleet.hub.work_sources.rate_gate import IWorkSourceRateBudgets, IWorkSourceRateGate
from winter_fleet.hub.work_sources.refusal_reader import IWorkSourceRefusalReader, IWorkSourceRefusalReaders
from winter_fleet.hub.work_sources.registry import BuiltWorkSource, StoreWorkSourceRegistry
from winter_fleet.hub.work_sources.source import WorkSourceAuthRefused, WorkSourceError


@dataclass(frozen=True)
class WorkSourceEntry:
    """One stored source record with the forge it names and the authorization of the credential it acts with —
    ``None`` for a source naming none — resolved to the adapter it names."""

    record: ConfiguredWorkSource
    forge: ConfiguredForge
    authorization: IWorkSourceAuthorization | None
    #: The source's forge key's rate gate; its adapter admits each call through it and teaches it.
    gate: IWorkSourceRateGate | None = None
    #: The source's forge kind's refusal reader, classifying a credential refusal its gate declines as a rate one.
    refusals: IWorkSourceRefusalReader | None = None

    @classmethod
    def of(
        cls,
        record: ConfiguredWorkSource,
        forge: ConfiguredForge,
        authorization: IWorkSourceAuthorization | None,
        budgets: IWorkSourceRateBudgets | None = None,
        refusals: IWorkSourceRefusalReaders | None = None,
    ) -> WorkSourceEntry:
        """The entry ``record``'s provider names; with ``budgets``, gated by the budget of the forge it names as the
        authorization's authority — the forge's anonymous budget when it has none; with ``refusals``, reading its
        forge's credential refusals by that forge's kind."""
        kinds: dict[str, type[WorkSourceEntry]] = {"github": GithubEntry}
        kind = kinds.get(record.fields.provider)
        if kind is None:
            raise WorkSourceError(f"work source {record.slug} has unknown provider {record.fields.provider!r}")
        authority = authorization.authority if authorization is not None else None
        gate = budgets.sweeping(record.fields.forge_id, authority, forge.kind) if budgets is not None else None
        reader = refusals(forge.kind) if refusals is not None else None
        return kind(record, forge, authorization, gate, reader)

    @classmethod
    def built(
        cls,
        record: ConfiguredWorkSource,
        *,
        forges: IReadForgeRepository,
        credentials: IReadCredentialRepository,
        authorizations: IWorkSourceAuthorizations,
        budgets: IWorkSourceRateBudgets,
        hold: HeldReads,
        client: WorkSourceClient,
        refusals: IWorkSourceRefusalReaders | None = None,
    ) -> BuiltWorkSource:
        """Build the record's adapter over ``client`` on its forge's addresses, authenticating with the authorization
        of the credential it acts with — :class:`WorkSourceAuthRefused` when the forge refuses the access that
        authorization is built on. The adapter is handed out behind ``hold``, held for the record's hold."""
        forge = forges.get(record.fields.forge_id)
        if forge is None:
            raise WorkSourceError(f"work source {record.slug} names no forge")
        try:
            credential = resolve_credential(record, credentials)
            authorization = authorizations.authorization(credential)
        except CredentialUnavailable as exc:
            raise WorkSourceError(f"work source {record.slug}: {exc}") from exc
        except ForgeMintRefused as exc:
            raise WorkSourceAuthRefused(f"work source {record.slug}", exc.classified) from exc
        except ForgeAccessUnavailable as exc:
            raise WorkSourceError(f"work source {record.slug}: its forge could not be read: {exc}") from exc
        entry = cls.of(record, forge, authorization, budgets, refusals)
        source = hold.binding(entry.source(client), record.work_source_id, record.fields.held_for)
        return BuiltWorkSource(record=record, source=source)

    @classmethod
    def registry(
        cls,
        *,
        records: IReadWorkSourceRepository,
        forges: IReadForgeRepository,
        credentials: IReadCredentialRepository,
        objects: ConfigObjectCache,
        authorizations: IWorkSourceAuthorizations,
        users: IReadUserRepository,
        work_item_store: IReadWorkItemRepository,
        edits: WorkItemEditService,
        resolution: GardenProposalDeliveryResolution,
        budgets: IWorkSourceRateBudgets,
        hold: HeldReads,
        client: WorkSourceClient,
        refusals: IWorkSourceRefusalReaders | None = None,
        close_forge_writes_enabled: bool | Callable[[], bool] = True,
    ) -> StoreWorkSourceRegistry:
        """Construct a store-backed registry; every configured source sends over ``client``, which the caller closes,
        ``budgets`` gates each one's forge calls, and ``refusals`` reads its forge kind's credential refusals."""
        return StoreWorkSourceRegistry(
            records=records,
            objects=objects,
            build=lambda record: cls.built(
                record,
                forges=forges,
                credentials=credentials,
                authorizations=authorizations,
                budgets=budgets,
                hold=hold,
                client=client,
                refusals=refusals,
            ),
            built_in=HubWorkSource(work_item_store, edits, users, resolution),
            close_forge_writes_enabled=close_forge_writes_enabled,
        )

    def source(self, client: httpx2.Client) -> IHoldableWorkSource:
        """The entry's adapter over ``client``; a source naming no secret is refused, whatever its kind."""
        if self.authorization is None:
            raise WorkSourceError(f"work source {self.record.slug} names no secret")
        return self.adapter(client, self.authorization.auth)

    @property
    def api_base(self) -> str:
        raise NotImplementedError

    def adapter(self, client: httpx2.Client, auth: httpx2.Auth) -> IHoldableWorkSource:
        raise NotImplementedError


class GithubEntry(WorkSourceEntry):
    @property
    def api_base(self) -> str:
        return self.forge.fields.api_base

    @property
    def web_base(self) -> str:
        """The forge's effective web origin."""
        return self.forge.web_origin

    def adapter(self, client: httpx2.Client, auth: httpx2.Auth) -> IHoldableWorkSource:
        return GitHubWorkSource(
            client,
            api_base=self.api_base,
            auth=auth,
            source_id=self.record.work_source_id,
            slug=self.record.slug,
            repo=self.record.fields.locator,
            web_base=self.web_base,
            gate=self.gate,
            refusals=self.refusals,
            forge_id=self.forge.forge_id,
            timeout=self.record.fields.timeout,
        )
