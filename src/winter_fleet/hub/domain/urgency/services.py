"""The urgency verbs — create, list, show, edit, retire, enable — the set's two reorders, the tenant's settings, and the
tenant's default read for a mint.

Each service loads what it needs, hands it to the model's pure functions, and passes the result to the repository
(``bzh:domain-orchestration-split``). A write that lands a position, changes the default, or retires an urgency is one
unit of work declaring its keyed locks once and re-reading under them what it decides on
(``bzh:write-reestablishes-read``); an edit is a compare-and-set on ``revision`` and locks nothing. The edge
resolves each urgency a write names before calling in (``bzh:domain-takes-objects``), and the unit re-reads it by id.
The caller publishes what a write moved once it commits (``bzh:publish-after-commit``)."""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.marks import Icon
from winter_fleet.foundation.roles import collaborator, domain_model
from winter_fleet.hub.domain.config.changes import ChangeContext
from winter_fleet.hub.domain.kernel import id_or_slug
from winter_fleet.hub.domain.kernel.locks import LockKey
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, ReadTransaction, Transaction
from winter_fleet.hub.domain.kernel.unset import UNSET, UnsetType
from winter_fleet.hub.domain.projects.color import ColorPick
from winter_fleet.hub.domain.urgency.chain import URGENCY_FIELD, ChainLinks, resolve_chain
from winter_fleet.hub.domain.urgency.model import (
    URGENCY_KIND,
    StatedUrgency,
    Urgency,
    UrgencyEdit,
    UrgencyId,
    UrgencyShape,
    UrgencySlug,
    UrgencyUnknown,
    moved_diff,
    require_live,
    require_retirable,
    require_slug_free,
)
from winter_fleet.hub.domain.urgency.order import OrderMove, PositionFact, UrgencyOrder, order_change
from winter_fleet.hub.domain.urgency.ports import (
    ClearedReference,
    IReadTenantSettings,
    IReadUrgencyChunks,
    IReadUrgencyOrder,
    IReadUrgencyRepository,
    IWriteTenantSettings,
    IWriteUrgencyChunks,
    IWriteUrgencyOrder,
    IWriteUrgencyRepository,
    UrgencyReferenceClearings,
    tenant_settings_lock,
    urgency_lock,
    urgency_order_lock,
)
from winter_fleet.hub.domain.urgency.settings import DEFAULT_GRAPH_NAME, DEFAULT_URGENCY_FIELD, TenantSettings


class TenantSettingsMissing(LookupError):
    """The tenant holds no settings — only a tenant whose creation has not yet seeded them."""

    def __init__(self) -> None:
        super().__init__("the tenant's settings are not seeded")


@dataclass(frozen=True)
class StoredUrgencies:
    """Resolves an urgency key against the store, one read per key. An urgency's slug never changes, so no slug it
    left names it."""

    urgencies: IReadUrgencyRepository

    def get(self, urgency_id: UrgencyId) -> Urgency | None:
        return self.urgencies.get(urgency_id)

    def get_by_slug(self, slug: UrgencySlug) -> Urgency | None:
        return self.urgencies.get_by_slug(slug.value)

    def get_by_former_slug(self, slug: UrgencySlug) -> Urgency | None:
        return None


@collaborator
@dataclass(frozen=True)
class HeldUrgencies:
    """Resolves urgency keys against one read of the tenant's urgencies. An urgency's slug never changes, so no slug
    it left names it."""

    by_id: Mapping[UrgencyId, Urgency]

    @classmethod
    def of(cls, urgencies: Sequence[Urgency]) -> HeldUrgencies:
        return cls({urgency.urgency_id: urgency for urgency in urgencies})

    def get(self, urgency_id: UrgencyId) -> Urgency | None:
        return self.by_id.get(urgency_id)

    def get_by_slug(self, slug: UrgencySlug) -> Urgency | None:
        return next((u for u in self.by_id.values() if u.slug == slug.value), None)

    def get_by_former_slug(self, slug: UrgencySlug) -> Urgency | None:
        return None


def resolve(urgencies: IReadUrgencyRepository, key: str) -> Urgency | None:
    """The urgency ``key`` names — by id, or by slug — or ``None``."""
    return id_or_slug.resolve(key, URGENCY_KIND, StoredUrgencies(urgencies))


def _settings(settings: IReadTenantSettings, *, transaction: Transaction | None = None) -> TenantSettings:
    held = settings.get(transaction=transaction)
    if held is None:
        raise TenantSettingsMissing
    return held


def configured_default_graph(settings: IReadTenantSettings) -> str:
    """The name the tenant's settings give the default graph; :data:`DEFAULT_GRAPH_NAME` before they are seeded."""
    held = settings.get()
    return DEFAULT_GRAPH_NAME if held is None else held.default_graph


@domain_model
@dataclass(frozen=True)
class UrgencyView:
    """An urgency as a read shows it: its place in the live order (``1`` the most urgent; ``None`` once retired),
    whether it is the tenant's default, and how many open chunks carry it."""

    urgency: Urgency
    place: int | None
    default: bool
    open_chunks: int


@domain_model
@dataclass(frozen=True)
class SettingsView:
    """The tenant's settings with the urgency they name as the default."""

    settings: TenantSettings
    default: Urgency


class UrgencyReading:
    """List and show urgencies: one read of the order, the settings, and one grouped count of open chunks beside the
    urgencies, never one read per urgency (``bzh:read-cost``)."""

    def __init__(
        self,
        *,
        urgencies: IReadUrgencyRepository,
        order: IReadUrgencyOrder,
        settings: IReadTenantSettings,
        chunks: IReadUrgencyChunks,
    ) -> None:
        self._urgencies = urgencies
        self._order = order
        self._settings = settings
        self._chunks = chunks

    def resolve(self, key: str) -> Urgency | None:
        return resolve(self._urgencies, key)

    def named(self, field: str, key: str) -> Urgency:
        """The urgency ``key`` on ``field`` names; :class:`UrgencyUnknown` when it names none."""
        found = self.resolve(key)
        if found is None:
            raise UrgencyUnknown(field, key)
        return found

    def namer(self) -> Callable[[str, str], Urgency]:
        """A ``(field, key)`` namer, like :meth:`named`, resolving every key against one read of the tenant's
        urgencies, taken on the first key — a request naming none reads none."""
        held: list[HeldUrgencies] = []

        def named(field: str, key: str) -> Urgency:
            if not held:
                held.append(HeldUrgencies.of(self._urgencies.list_all()))
            found = id_or_slug.resolve(key, URGENCY_KIND, held[0])
            if found is None:
                raise UrgencyUnknown(field, key)
            return found

        return named

    def live(self, field: str, key: str) -> Urgency:
        """The live urgency ``key`` on ``field`` names — a mint's stated urgency, checked before its unit;
        :class:`UrgencyUnknown` when it names none, :class:`UrgencyRetired` when it names a retired one."""
        return require_live(field, key, self.resolve(key))

    def list(self, *, include_retired: bool = False) -> list[UrgencyView]:
        """The live urgencies in order, most urgent first; with ``include_retired``, the retired ones too, each at
        its standing place."""
        order = self._order.order()
        return self._views(self._in(order, include_retired=include_retired), order)

    def ordered(self) -> list[Urgency]:
        """The live urgencies in order, most urgent first, without the counts and places a view carries."""
        return self._in(self._order.order(), include_retired=False)

    def _in(self, order: UrgencyOrder, *, include_retired: bool) -> list[Urgency]:
        by_id = {u.urgency_id: u for u in self._urgencies.list_all()}
        return [by_id[p.urgency_id] for p in order.placed if include_retired or not p.retired]

    def by_id(self, *, transaction: ReadTransaction | None = None) -> dict[UrgencyId, Urgency]:
        """Every urgency of the tenant by id, the retired ones included, in one read — what a response naming
        chunks' urgencies joins them to. The read joins ``transaction`` when one is given."""
        return {u.urgency_id: u for u in self._urgencies.list_all(transaction=transaction)}

    def get_many(self, urgency_ids: Iterable[UrgencyId]) -> dict[UrgencyId, Urgency]:
        """The named urgencies by id, the retired ones included — what a page naming its chunks' urgencies joins
        them to, read by the page's ids rather than the tenant's whole set."""
        return self._urgencies.get_many(urgency_ids)

    def default_id(self) -> UrgencyId:
        """The id of the urgency the tenant's settings name as the default, in one read of the settings."""
        return _settings(self._settings).default_urgency_id

    def settings(self) -> TenantSettings:
        """The tenant's settings, in one read."""
        return _settings(self._settings)

    def view(self, urgency: Urgency) -> UrgencyView:
        (view,) = self._views([urgency], self._order.order())
        return view

    def icon(self, urgency: Urgency) -> Icon | None:
        return self._urgencies.icon(urgency.urgency_id)

    def icons(self) -> dict[UrgencyId, Icon]:
        """The icon bytes of every urgency carrying one — only the config document's export carries them."""
        return self._urgencies.icons()

    def _views(self, shown: Sequence[Urgency], order: UrgencyOrder) -> list[UrgencyView]:
        default_id = _settings(self._settings).default_urgency_id
        places = {p.urgency_id: index for index, p in enumerate(order.live(), start=1)}
        counts = self._chunks.open_counts([u.urgency_id for u in shown])
        return [
            UrgencyView(
                urgency=u,
                place=places.get(u.urgency_id),
                default=u.urgency_id == default_id,
                open_chunks=counts.get(u.urgency_id, 0),
            )
            for u in shown
        ]


class UrgencyAuthoring:
    """Create and edit an urgency. A create lands a position, so it takes the set's lock and re-reads the order and
    the slug under it; an edit is a compare-and-set on ``revision``."""

    def __init__(
        self,
        *,
        urgencies: IWriteUrgencyRepository,
        order: IWriteUrgencyOrder,
        transactions: IHubTransactions,
        pick: ColorPick,
        clock: IClock,
    ) -> None:
        self._urgencies = urgencies
        self._order = order
        self._transactions = transactions
        self._pick = pick
        self._clock = clock

    def create(self, shape: UrgencyShape, ctx: ChangeContext, *, after: Urgency | None | UnsetType = UNSET) -> Urgency:
        """Create an urgency at the least urgent end, or just after ``after``, which the order re-read under the lock
        confirms live — first under ``None``. A create stating no color takes the palette color the live urgencies use
        least."""
        at = self._clock.now()
        with self._transactions.begin() as transaction:
            locked = transaction.lock_set(keys=[urgency_order_lock()])
            held = self._urgencies.list_all(transaction=locked)
            urgency, mark, change = Urgency.new(
                shape,
                ctx,
                siblings=lambda: [u.color for u in held if not u.retired],
                pick=self._pick,
                at=at,
            )
            require_slug_free(urgency.slug, next((u for u in held if u.slug == urgency.slug), None))
            order = self._order.order(transaction=locked)
            anchor = None if after is UNSET or after is None else after.urgency_id
            position, renumber = order.landing(anchor, last=after is UNSET)
            self._order.record_positions(
                renumber, from_seq=order.seq, at=at, by=ctx.actor, change=None, transaction=locked
            )
            return self._urgencies.create(urgency, mark=mark, position=position, change=change, transaction=locked)

    def edit(self, urgency: Urgency, edit: UrgencyEdit, ctx: ChangeContext, *, if_match: int | None) -> Urgency:
        """Apply a sparse edit; one that changes nothing writes nothing."""
        decided = urgency.edit(edit, ctx, if_match=if_match, at=self._clock.now())
        if decided is None:
            return urgency
        edited, mark, change = decided
        return self._urgencies.update(edited, mark=mark, from_revision=urgency.revision, change=change)


@domain_model
@dataclass(frozen=True)
class Retired:
    """A retire's outcome: the urgency as it stands, and the open chunks it moved — none when it moved nothing or
    the urgency was already retired."""

    urgency: Urgency
    moved: tuple[str, ...]
    #: The records whose references to the urgency the retire cleared.
    cleared: tuple[ClearedReference, ...] = ()


class UrgencyLifecycle:
    """Retire and enable an urgency, each under the set's lock. A retire locks its open chunks (read ahead), then the
    settings, the urgency and ``move_to``; re-reads all, refuses, then retires, moves, and clears ``references`` in
    one unit — rerunning wider if the re-read finds a chunk outside the locked set. An enable re-reads the urgency
    under its lock and restores neither chunks nor references."""

    def __init__(
        self,
        *,
        urgencies: IWriteUrgencyRepository,
        settings: IReadTenantSettings,
        chunks: IWriteUrgencyChunks,
        transactions: IHubTransactions,
        clock: IClock,
        references: UrgencyReferenceClearings,
    ) -> None:
        self._urgencies = urgencies
        self._settings = settings
        self._chunks = chunks
        self._transactions = transactions
        self._clock = clock
        self._references = tuple(references)

    def retire(
        self,
        urgency: Urgency,
        ctx: ChangeContext,
        *,
        move_to: StatedUrgency | None,
        may_control: bool,
        if_match: int | None,
    ) -> Retired:
        """Retire ``urgency``, moving its open chunks to the urgency ``move_to`` names. Retiring a retired urgency
        writes nothing. ``may_control`` says whether the writer may edit chunks, which a retire moving any needs."""
        named = None if move_to is None else move_to.urgency
        keys = [tenant_settings_lock(), urgency_order_lock(), urgency_lock(urgency.urgency_id)]
        if named is not None and named.urgency_id != urgency.urgency_id:
            keys.append(urgency_lock(named.urgency_id))
        chunk_ids = frozenset(self._chunks.open_chunks(urgency.urgency_id))
        while True:
            outcome = self._retire(
                urgency, ctx, keys, chunk_ids, move_to=move_to, may_control=may_control, if_match=if_match
            )
            if isinstance(outcome, Retired):
                return outcome
            chunk_ids = chunk_ids | outcome

    def _retire(
        self,
        urgency: Urgency,
        ctx: ChangeContext,
        keys: Sequence[LockKey],
        chunk_ids: frozenset[str],
        *,
        move_to: StatedUrgency | None,
        may_control: bool,
        if_match: int | None,
    ) -> Retired | frozenset[str]:
        """One run of the retire's unit over ``chunk_ids``: the retire, or — writing nothing — the open chunks the
        re-read found outside the locked set."""
        named = None if move_to is None else move_to.urgency
        at = self._clock.now()
        with self._transactions.begin() as transaction:
            locked = transaction.lock_set(chunks=sorted(chunk_ids), keys=keys)
            current = self._urgencies.get(urgency.urgency_id, transaction=locked)
            assert current is not None, "an urgency is never deleted"
            current.require_revision(if_match)
            if not current.retires_to(True):
                return Retired(current, ())
            default_id = _settings(self._settings, transaction=locked).default_urgency_id
            open_chunks = self._chunks.open_chunks(current.urgency_id, transaction=locked)
            unlocked = frozenset(open_chunks) - chunk_ids
            if unlocked:
                return unlocked
            target = None if named is None else self._urgencies.get(named.urgency_id, transaction=locked)
            destination = require_retirable(
                current,
                default_id=default_id,
                open_chunks=len(open_chunks),
                move_to_key=None if move_to is None else move_to.key,
                move_to=target,
                may_control=may_control,
            )
            moved = (
                self._chunks.move(
                    open_chunks, from_id=current.urgency_id, to=destination.urgency_id, transaction=locked
                )
                if destination is not None
                else []
            )
            cleared = [
                record
                for references in self._references
                for record in references.clear(current, ctx, at=at, transaction=locked)
            ]
            decided = current.set_retired(True, ctx, if_match=None, at=at, extra=moved_diff(destination, len(moved)))
            assert decided is not None, "the model answered the no-op above"
            retired, change = decided
            stored = self._urgencies.record_lifecycle(
                retired,
                retired=True,
                from_revision=current.revision,
                at=at,
                by=ctx.actor,
                change=change,
                transaction=locked,
            )
        return Retired(stored, tuple(moved), tuple(cleared))

    def enable(self, urgency: Urgency, ctx: ChangeContext, *, if_match: int | None) -> Urgency:
        """Bring a retired urgency back at its standing place; enabling a live one writes nothing."""
        at = self._clock.now()
        with self._transactions.begin() as transaction:
            locked = transaction.lock_set(keys=[urgency_order_lock(), urgency_lock(urgency.urgency_id)])
            current = self._urgencies.get(urgency.urgency_id, transaction=locked)
            assert current is not None, "an urgency is never deleted"
            decided = current.set_retired(False, ctx, if_match=if_match, at=at)
            if decided is None:
                return current
            enabled, change = decided
            return self._urgencies.record_lifecycle(
                enabled,
                retired=False,
                from_revision=current.revision,
                at=at,
                by=ctx.actor,
                change=change,
                transaction=locked,
            )


class UrgencyOrdering:
    """The set's two reorders. Each takes the set's lock, re-reads the order under it, and appends the position facts
    and one ``urgency_order`` change row only when something moves."""

    def __init__(
        self,
        *,
        tenant_id: str,
        order: IWriteUrgencyOrder,
        transactions: IHubTransactions,
        clock: IClock,
    ) -> None:
        self._tenant_id = tenant_id
        self._order = order
        self._transactions = transactions
        self._clock = clock

    def set_order(self, urgencies: Sequence[Urgency], ctx: ChangeContext) -> OrderMove | None:
        """Set the whole live order to ``urgencies``, naming every live urgency once; the order re-read under the lock
        refuses a retired one. The move made, ``None`` when nothing moved."""
        with self._transactions.begin() as transaction:
            locked = transaction.lock_set(keys=[urgency_order_lock()])
            order = self._order.order(transaction=locked)
            return self._record(order, order.whole([u.urgency_id for u in urgencies]), ctx, locked)

    def move(self, urgency: Urgency, ctx: ChangeContext, *, after: Urgency | None) -> OrderMove | None:
        """Move ``urgency`` to just after ``after``, first under ``None``; the order re-read under the lock refuses a
        retired one. The move made, ``None`` when nothing moved."""
        with self._transactions.begin() as transaction:
            locked = transaction.lock_set(keys=[urgency_order_lock()])
            order = self._order.order(transaction=locked)
            anchor = None if after is None else after.urgency_id
            return self._record(
                order, order.move(urgency.urgency_id, after=anchor), ctx, locked, moving=urgency.urgency_id
            )

    def _record(
        self,
        order: UrgencyOrder,
        facts: Sequence[PositionFact],
        ctx: ChangeContext,
        transaction: Transaction,
        *,
        moving: UrgencyId | None = None,
    ) -> OrderMove | None:
        if not facts:
            return None
        move = OrderMove(order, order.after(facts), moving)
        at = self._clock.now()
        change = order_change(ctx, self._tenant_id, move.before, move.after, at=at)
        self._order.record_positions(
            facts, from_seq=order.seq, at=at, by=ctx.actor, change=change, transaction=transaction
        )
        return move


class TenantSettingsService:
    """Show and edit the tenant's settings. An edit naming a default takes the settings' lock and the named urgency's,
    and confirms under them that it is live, so the default never lands on an urgency being retired."""

    def __init__(
        self,
        *,
        settings: IWriteTenantSettings,
        urgencies: IReadUrgencyRepository,
        transactions: IHubTransactions,
        clock: IClock,
    ) -> None:
        self._settings = settings
        self._urgencies = urgencies
        self._transactions = transactions
        self._clock = clock

    def show(self) -> SettingsView:
        settings = _settings(self._settings)
        default = self._urgencies.get(settings.default_urgency_id)
        assert default is not None, "the default always names a stored urgency"
        return SettingsView(settings, default)

    def edit(
        self,
        ctx: ChangeContext,
        *,
        default_urgency: Urgency | UnsetType,
        default_graph: str | UnsetType = UNSET,
        if_match: int | None,
    ) -> SettingsView:
        """A sparse edit: an absent field leaves it, and a retired ``default_urgency`` is refused. ``default_graph`` is
        a name, checked by :func:`default_graph_name` before it arrives here, and names no stored graph. One that
        changes nothing writes nothing."""
        if default_urgency is UNSET and default_graph is UNSET:
            current = self.show()
            current.settings.require_revision(if_match)
            return current
        named = (
            None
            if default_urgency is UNSET
            else require_live(DEFAULT_URGENCY_FIELD, default_urgency.slug, default_urgency)
        )
        keys = [tenant_settings_lock()] + ([] if named is None else [urgency_lock(named.urgency_id)])
        with self._transactions.begin() as transaction:
            locked = transaction.lock_set(keys=keys)
            settings = _settings(self._settings, transaction=locked)
            held = self._urgencies.get(settings.default_urgency_id, transaction=locked)
            assert held is not None, "the default always names a stored urgency"
            default = (
                held
                if named is None
                else require_live(
                    DEFAULT_URGENCY_FIELD, named.slug, self._urgencies.get(named.urgency_id, transaction=locked)
                )
            )
            decided = settings.edited(
                default=None if named is None else (default, held),
                default_graph=None if default_graph is UNSET else default_graph,
                ctx=ctx,
                if_match=if_match,
                at=self._clock.now(),
            )
            if decided is None:
                return SettingsView(settings, default)
            edited, change = decided
            stored = self._settings.update(edited, from_revision=settings.revision, change=change, transaction=locked)
        return SettingsView(stored, default)


@domain_model
@dataclass(frozen=True)
class MintAhead:
    """A mint's urgency chain as read ahead of its unit: the id each link names, and the default's.
    :meth:`lock_keys` names the locks the unit declares beside its own — the settings' and every named urgency's."""

    default_id: UrgencyId
    links: ChainLinks[UrgencyId] = field(default_factory=ChainLinks[UrgencyId])

    def lock_keys(self) -> list[LockKey]:
        named = set(self.links.named()) - {self.default_id}
        return [*default_lock_keys(self.default_id), *sorted(urgency_lock(urgency_id) for urgency_id in named)]


class TenantDefault:
    """The mint's urgency seam (``bzh:write-reestablishes-read``): :meth:`ahead`, before the mint's unit, names the
    locks of the default and of every urgency a link names, retired or not; :meth:`resolve`, under them, re-reads
    each and resolves the chain (:func:`~winter_fleet.hub.domain.urgency.chain.resolve_chain`)."""

    def __init__(self, *, settings: IReadTenantSettings, urgencies: IReadUrgencyRepository) -> None:
        self._settings = settings
        self._urgencies = urgencies

    def ahead(
        self, *, stated: Urgency | None = None, chore: UrgencyId | None = None, routine: UrgencyId | None = None
    ) -> MintAhead:
        """The chain ahead of the unit: ``stated`` — the urgency the request names, which the edge resolved and
        confirmed live — and the ids a chore's override and a routine's default name."""
        return MintAhead(
            default_id=_settings(self._settings).default_urgency_id,
            links=ChainLinks(stated=None if stated is None else stated.urgency_id, chore=chore, routine=routine),
        )

    def resolve(self, ahead: MintAhead, transaction: Transaction) -> Urgency:
        """The urgency the chunk is minted with, read under the locks ``ahead`` named.
        :class:`~winter_fleet.hub.domain.urgency.model.UrgencyRetired` when the stated urgency was retired since."""
        settings = _settings(self._settings, transaction=transaction)
        default = require_live(
            DEFAULT_URGENCY_FIELD,
            settings.default_urgency_id,
            self._urgencies.get(settings.default_urgency_id, transaction=transaction),
        )
        links = ahead.links
        return resolve_chain(
            ChainLinks(
                stated=self._again(URGENCY_FIELD, links.stated, transaction),
                chore=self._again(URGENCY_FIELD, links.chore, transaction),
                routine=self._again(DEFAULT_URGENCY_FIELD, links.routine, transaction),
            ),
            default,
        )

    def _again(self, field: str, urgency_id: UrgencyId | None, transaction: Transaction) -> Urgency | None:
        return None if urgency_id is None else reread(self._urgencies, field, urgency_id, transaction=transaction)


def reread(
    urgencies: IReadUrgencyRepository, field: str, urgency_id: UrgencyId, *, transaction: Transaction
) -> Urgency:
    """The urgency ``urgency_id`` names, read again in ``transaction`` under its lock; :class:`UrgencyUnknown`, naming
    ``field``, when none is stored."""
    held = urgencies.get(urgency_id, transaction=transaction)
    if held is None:
        raise UrgencyUnknown(field, urgency_id)
    return held


class UrgencyReferences:
    """Holds still the urgencies a routine's or a chore's write newly names: :meth:`held` opens one unit locking them
    all and confirms each live under the locks, so no reference lands on an urgency in the moment it is retired
    (``bzh:write-reestablishes-read``)."""

    def __init__(self, *, urgencies: IReadUrgencyRepository, transactions: IHubTransactions) -> None:
        self._urgencies = urgencies
        self._transactions = transactions

    @contextmanager
    def held(self, named: Mapping[str, UrgencyId]) -> Generator[Transaction | None, None, None]:
        """``named`` maps each field that names an urgency to its id. With none named it opens no unit and yields
        ``None``; otherwise it yields the locked unit the write joins. :class:`UrgencyUnknown` or
        :class:`UrgencyRetired`, naming the field, when one is not live under the locks."""
        if not named:
            yield None
            return
        keys = sorted({urgency_lock(urgency_id) for urgency_id in named.values()})
        with self._transactions.begin() as transaction:
            locked = transaction.lock_set(keys=keys)
            held = HeldUrgencies.of(self._urgencies.list_all(transaction=locked))
            for field, urgency_id in named.items():
                require_live(field, urgency_id, held.get(urgency_id))
            yield locked


def default_lock_keys(default_id: UrgencyId) -> list[LockKey]:
    """The keyed locks a mint writing the default ``default_id`` declares: the settings' and the urgency's."""
    return [tenant_settings_lock(), urgency_lock(default_id)]
