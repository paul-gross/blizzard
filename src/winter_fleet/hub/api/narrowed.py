"""A view route's reads: the request's own, over the projects where its caller holds the route's verb.

What a view route returns is read, and its view assembled, through the :class:`NarrowedReads` a :func:`narrowed`
dependency opens — never through the tenant's shared read ports, which a census test fails it for."""

# No postponed annotations here: FastAPI reads the nested dependency's annotations at runtime.
from collections.abc import Callable
from typing import Annotated, Any

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import Depends

from winter_fleet.auth_core import Permission
from winter_fleet.hub.api.access import Access, RequestAccess
from winter_fleet.hub.auth.reach import TENANT
from winter_fleet.hub.auth.reach import AllProjects as HeldEverywhere
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.scopes.narrowed import INarrowedReadsOpener, NarrowedReads
from winter_fleet.hub.tenancy import AllProjects


def reads_of(
    held: HeldEverywhere | frozenset[ProjectId], access: Access, opener: INarrowedReadsOpener
) -> NarrowedReads:
    """The reads of the projects ``held``."""
    return opener.open(
        AllProjects() if isinstance(held, HeldEverywhere) else frozenset(held),
        tenant_view=access.allows(Permission.FLEET_VIEW, TENANT),
    )


def narrowed(verb: Permission) -> Callable[..., NarrowedReads]:
    """The dependency opening the request's reads of the projects ``verb`` counts in — every project when it is held
    across the tenant, none when it is held nowhere."""

    @inject_sync
    def _narrowed(access: RequestAccess, opener: FromDishka[INarrowedReadsOpener]) -> NarrowedReads:
        return reads_of(access.where(verb), access, opener)

    setattr(_narrowed, "__narrows__", verb)  # noqa: B010 — a function carries no declared attribute to assign
    return _narrowed


def narrows(dependency: Any) -> Permission | None:
    """The verb ``dependency`` narrows a request's reads by, or ``None`` when it opens no narrowed reads."""
    verb = getattr(dependency, "__narrows__", None)
    return verb if isinstance(verb, Permission) else None


#: The request's reads of the projects its caller views.
Viewed = Annotated[NarrowedReads, Depends(narrowed(Permission.FLEET_VIEW))]

#: The request's reads of the projects its caller reads transcripts in.
TranscriptsRead = Annotated[NarrowedReads, Depends(narrowed(Permission.TRANSCRIPT_READ))]
