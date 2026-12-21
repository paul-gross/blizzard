from __future__ import annotations

from winter_fleet.foundation.setting_names import RUNNER_DIR, RUNNER_URL

# The runtime root a dir-taking verb resolves: an explicit `--dir`, then `WR_DIR` (or its deprecated `BZ_RUNNER_DIR`),
# then the cwd.
ENV_RUNNER_DIR = RUNNER_DIR.envvars
DEFAULT_DIR = "."
# The operator's TCP address for the local API, overriding the socket.
ENV_LOCAL_API_URL = RUNNER_URL.envvars
