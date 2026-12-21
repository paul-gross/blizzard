"""The environment variable that carries one runner's hub token."""

from __future__ import annotations

import re

from winter_fleet.foundation.setting_names import HUB_TOKEN_PREFIX, RUNNER_HOST_TOKEN

#: What every runner's token variable starts with; the runner's normalised name follows. Its deprecated
#: ``BZ_HUB_TOKEN_`` spelling is read beside it.
HUB_TOKEN_VARIABLE_PREFIX = HUB_TOKEN_PREFIX.name

#: The variable that carries a host's one host token; its deprecated ``BZ_HOST_TOKEN`` is read beside it.
HOST_TOKEN_VARIABLE = RUNNER_HOST_TOKEN.name

#: The characters a runner's upper-cased name loses to :data:`NAME_REPLACEMENT`: everything outside ``[A-Z0-9]``.
NAME_REPLACE_PATTERN = r"[^A-Z0-9]"
NAME_REPLACEMENT = "_"

_OUTSIDE_NAME_ALPHABET = re.compile(NAME_REPLACE_PATTERN)


def hub_token_variable(runner_name: str) -> str:
    """``WR_HUB_TOKEN_<NAME>``: the runner's name upper-cased with every character outside ``[A-Z0-9]``
    replaced by ``_`` — ``r-claude`` reads ``WR_HUB_TOKEN_R_CLAUDE``."""
    return HUB_TOKEN_VARIABLE_PREFIX + _OUTSIDE_NAME_ALPHABET.sub(NAME_REPLACEMENT, runner_name.upper())
