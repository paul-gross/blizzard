from __future__ import annotations

# The runtime root a dir-taking verb resolves: an explicit `--dir`, then `BZ_RUNNER_DIR`, then the cwd.
ENV_RUNNER_DIR = "BZ_RUNNER_DIR"
DEFAULT_DIR = "."
# The operator's TCP address for the local API, overriding the socket.
ENV_LOCAL_API_URL = "BZ_RUNNER_URL"
