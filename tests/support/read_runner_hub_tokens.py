"""Print the hub token each runner of a host directory holds sealed in its store, as JSON by runner name — ``null`` for
a runner with no id or no stored token. The Playwright harness reads a runner's issued token here, since `runner init`
seals it in the store and writes it nowhere else; the host's key is read from this process's environment, never
minted."""

import json
import os
from pathlib import Path
from sys import argv
from typing import cast

from winter_fleet.cli.config_inputs import packaged_flag_registry, strict_config
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.foundation.setting_names import RUNNER_STRICT_CONFIG
from winter_fleet.runner.cli.host_command_root import host_command_root
from winter_fleet.runner.host_config import HostConfig
from winter_fleet.runner.hub.sealed_tokens import HubTokens, StoredTokenState


def main() -> None:
    root = Path(argv[1]).resolve()
    config = HostConfig.load(root, flag_registry=packaged_flag_registry(), strict=strict_config(RUNNER_STRICT_CONFIG))
    held: dict[str, str | None] = {}
    with host_command_root(
        config, clock=SystemClock(), environ=os.environ, collaborators={"tokens": HubTokens}
    ) as opened:
        tokens = cast(HubTokens, opened["tokens"])
        for entry in config.runners:
            stored = tokens.stored(entry.id) if entry.id is not None else None
            held[entry.name] = stored.value if stored is not None and stored.state is StoredTokenState.OPENED else None
    print(json.dumps(held))


if __name__ == "__main__":
    main()
