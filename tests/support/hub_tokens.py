"""A host's sealed runner hub tokens under its own key, for tests that seal, replace or read a runner's token row —
the one seam a test gives a runner its hub token through, since a host reads a runner's token from its store alone."""

from __future__ import annotations

import os
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path

from winter_fleet.foundation.clock import SystemClock
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.runner.cli.host_command_root import host_command_root
from winter_fleet.runner.host_config import BuiltRunner, HostConfig
from winter_fleet.runner.hosting.model import HaltedRunner
from winter_fleet.runner.hub.sealed_tokens import FIRST_REVISION, HubTokens, StoredToken
from winter_fleet.runner.store.schema import runner_hub_tokens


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


def seal_runner_token(
    root: Path, db_url: str, runner_id: str, token: str, *, environ: Mapping[str, str] | None = None
) -> None:
    """Seal ``token`` as runner ``runner_id``'s hub token in the host at ``root``'s migrated store ``db_url``, at its
    next revision, as `winter-fleet runner token set` does; the host's key is minted when it holds none."""
    with host_hub_tokens(root, db_url, environ=environ) as tokens:
        tokens.replace(runner_id, token, verdict=None)


def projected_holding(config: HostConfig, token: str) -> tuple[BuiltRunner | HaltedRunner, ...]:
    """Each ``[[runner]]`` of ``config`` projected over a stored row holding ``token``, with no store read."""
    return tuple(config.project(entry, StoredToken.opened(token, FIRST_REVISION)) for entry in config.runners)


def drop_sealed_tokens(db_url: str) -> None:
    """Delete every runner's sealed token row from the store ``db_url``, as a store holding no runner's token leaves
    it."""
    engine = create_engine_from_url(db_url)
    try:
        with engine.begin() as conn:
            conn.execute(runner_hub_tokens.delete())
    finally:
        engine.dispose()
