"""A host's sealed runner hub tokens under its own key, for tests that seal, replace or read a runner's token row."""

from __future__ import annotations

import os
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path

from blizzard.foundation.clock import SystemClock
from blizzard.runner.cli.host_command_root import host_command_root
from blizzard.runner.host_config import HostConfig
from blizzard.runner.hub.sealed_tokens import HubTokens, StoredToken


@contextmanager
def host_hub_tokens(root: Path, db_url: str, *, environ: Mapping[str, str] | None = None) -> Generator[HubTokens]:
    """The host at ``root``'s tokens over its migrated store ``db_url``, resolved from the host command root, minting
    its key when it holds none; its key is read from ``environ``, else the process's."""
    with host_command_root(
        HostConfig(root=root, db_url=db_url),
        clock=SystemClock(),
        environ=os.environ if environ is None else environ,
        collaborators={"tokens": HubTokens},
    ) as opened:
        tokens = opened["tokens"]
        assert isinstance(tokens, HubTokens)
        yield tokens.ready_to_seal()


def opened_hub_token(root: Path, db_url: str, runner_id: str, *, environ: Mapping[str, str]) -> StoredToken:
    """``runner_id``'s stored-token outcome on the host at ``root``, read without minting the host's key: a row with
    no key to open it is unreadable."""
    with host_command_root(
        HostConfig(root=root, db_url=db_url), clock=SystemClock(), environ=environ, collaborators={"tokens": HubTokens}
    ) as opened:
        tokens = opened["tokens"]
        assert isinstance(tokens, HubTokens)
        return tokens.stored(runner_id)
