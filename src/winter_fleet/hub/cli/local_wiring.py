"""The hub local verbs' area registrations: each verb's borrowed inputs and its command-local service, at ``PROCESS``,
the root lifetime of the hub translation the verb's one container is built on."""

from __future__ import annotations

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.registry.interface import Lifetime, Ref, Registry, port
from winter_fleet.hub.cli.local_services import (
    ForgePreflight,
    ImportTenants,
    KeyRotation,
    LegacyImport,
    RotationTenants,
)
from winter_fleet.hub.domain.config.legacy_keys import LegacyKeys
from winter_fleet.hub.domain.observability.invariants import IHubInvariantChecker
from winter_fleet.hub.store.errors import HubStoreConnections


def register_import_legacy(registry: Registry) -> None:
    """Declare the keys the command read, the import's tenant accessor, and the import."""
    registry.context(port(LegacyKeys), lifetime=Lifetime.PROCESS)
    registry.context(port(ImportTenants), lifetime=Lifetime.PROCESS)
    registry.service(LegacyImport, lifetime=Lifetime.PROCESS)


def register_rotate_key(registry: Registry) -> None:
    """Declare the rotation's tenant accessor and the rotation."""
    registry.context(port(RotationTenants), lifetime=Lifetime.PROCESS)
    registry.service(KeyRotation, lifetime=Lifetime.PROCESS)


def register_check_forges(registry: Registry) -> None:
    """Declare the borrowed store connections and the forge pre-flight over them; the verb opens no other graph."""
    registry.context(port(HubStoreConnections), lifetime=Lifetime.PROCESS)
    registry.service(ForgePreflight, lifetime=Lifetime.PROCESS)


def register_check_invariants(registry: Registry, checker: Ref[IHubInvariantChecker]) -> None:
    """Declare the borrowed store connections and clock, and the checker's port over ``checker``; the verb opens no
    other graph."""
    registry.context(port(HubStoreConnections), lifetime=Lifetime.PROCESS)
    registry.context(port(IClock), lifetime=Lifetime.PROCESS)
    registry.alias(port(IHubInvariantChecker), checker)
