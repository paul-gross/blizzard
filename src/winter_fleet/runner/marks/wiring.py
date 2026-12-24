"""The marks area's host registrations."""

from __future__ import annotations

from winter_fleet.foundation.registry.interface import Lifetime, Registry, port
from winter_fleet.runner.marks.images import IReadMarkFiles, MarkImages
from winter_fleet.runner.marks.internal.mark_files import HostMarkFiles


def register_host_infrastructure(registry: Registry) -> None:
    """The host's mark images, read from under the root the process root registers."""
    files = registry.service(HostMarkFiles, lifetime=Lifetime.PROCESS)
    registry.alias(port(IReadMarkFiles), files)
    registry.service(MarkImages, lifetime=Lifetime.PROCESS)
