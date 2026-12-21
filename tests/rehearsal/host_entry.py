"""Start an installed host with its socket reached through an open directory descriptor.

Arguments: the host root, the console script that runs the host, then that script's own arguments."""

import os
import sys
from importlib import import_module
from importlib.metadata import entry_points
from importlib.util import find_spec
from pathlib import Path

#: The installed release's package; a release before 0.7.0 holds it as `blizzard`.
PACKAGE = "winter_fleet" if find_spec("winter_fleet") else "blizzard"
HostLayout = import_module(f"{PACKAGE}.runner.host_layout").HostLayout

root = Path(sys.argv.pop(1))
script = sys.argv.pop(1)
fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
HostLayout.socket_path = property(lambda self: Path(f"/proc/self/fd/{fd}/host.sock"))

next(iter(entry_points(group="console_scripts", name=script))).load()()
