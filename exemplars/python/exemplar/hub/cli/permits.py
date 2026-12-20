"""``blizzard hub permits`` — the tenant's permits, read through a service the command's container owns."""

# exemplar: bzh:dependency-injection — the verb names its collaborator by type and builds nothing; its own services
# register in ``permits_wiring.py`` beside it, never in the shared client area ``hub/cli/wiring.py``.

from __future__ import annotations

import click

from exemplar.hub.cli import permits_wiring
from exemplar.hub.cli.permit_reader import PermitReader
from winter_fleet.hub.cli.command import FleetCommand
from winter_fleet.hub.cli.project_option import project_option


@click.command(name="permits", cls=FleetCommand, collaborators={"reader": PermitReader}, area=permits_wiring.register)
@project_option(required_by_hub=False)
def permits(reader: PermitReader, project: str | None) -> None:
    """The tenant's permits, newest requested first."""
    reader.show(project)
