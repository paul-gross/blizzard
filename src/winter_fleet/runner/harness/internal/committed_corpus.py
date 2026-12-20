"""The filesystem driver behind ``ICompatibilityCorpus``: the committed ``contracts/`` tree."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from winter_fleet.foundation.roles import collaborator
from winter_fleet.runner.harness.json_value import JsonValue, decode_json
from winter_fleet.runner.harness.offline_compatibility import ICompatibilityCorpus

# Package-relative: the wheel ships only `src/winter_fleet`, so the corpus lives under `harness/contracts`.
DEFAULT_CORPUS_ROOT = Path(__file__).resolve().parent.parent / "contracts"


@collaborator
@dataclass(frozen=True)
class CommittedCorpus:
    """``<root>/<harness_id>/<version>/manifest.json`` on disk; ``root`` defaults to this
    package's own ``contracts/`` tree."""

    root: Path = DEFAULT_CORPUS_ROOT

    def versions(self, harness_id: str) -> tuple[str, ...]:
        harness_dir = self.root / harness_id
        if not harness_dir.is_dir():
            return ()
        return tuple(
            child.name for child in harness_dir.iterdir() if child.is_dir() and (child / "manifest.json").is_file()
        )

    def manifest(self, harness_id: str, version: str) -> Mapping[str, JsonValue] | None:
        try:
            manifest = decode_json((self.root / harness_id / version / "manifest.json").read_text())
        except (OSError, ValueError):
            return None
        return manifest if isinstance(manifest, dict) else None


_compatibility_corpus_conforms: type[ICompatibilityCorpus] = CommittedCorpus
