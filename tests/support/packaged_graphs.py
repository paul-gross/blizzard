"""The packaged default graph's inlined YAML, for tests that mint the default graph by hand."""

from __future__ import annotations

from functools import cache

from blizzard.hub.documents import YAML_CODEC
from blizzard.hub.graphs import PACKAGED


@cache
def packaged_default_yaml() -> str:
    """The packaged default graph's inlined YAML, derived once for every reader."""
    return PACKAGED.default.inlined_yaml(YAML_CODEC)
