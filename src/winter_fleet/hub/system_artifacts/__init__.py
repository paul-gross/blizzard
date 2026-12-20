"""Packaged system artifacts — Winter Fleet's own read-only documents, published under
``ArtifactScope.SYSTEM`` in a global, slash-bearing namespace. Loaded the way packaged
graphs are (:mod:`winter_fleet.hub.graphs`): one file per name, its name derived from its path
under the packaged root, resolved fresh on every read — nothing here is cached or synced
to a store (``bzh:system-scope-reads-live``)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from winter_fleet.foundation.roles import collaborator
from winter_fleet.hub.domain.artifact.model import is_valid_system_artifact_name

#: Every packaged document's own extension — stripped to form the artifact's name.
_SUFFIX = ".md"

#: Filenames that never publish despite carrying `_SUFFIX` — directory documentation, not a
#: document Winter Fleet means to serve (the one realistic accident: a `README.md` here).
_NEVER_PUBLISHED = frozenset({"README.md"})


class SystemArtifactNameInvalid(ValueError):
    """A packaged file's derived name fails :func:`is_valid_system_artifact_name`, raised eagerly (pinned:
    ``tests/unit/hub/system_artifacts/test_loader.py::test_a_malformed_derived_name_raises_naming_it_and_its_path``)."""

    def __init__(self, name: str, path: Path) -> None:
        super().__init__(f"packaged system artifact at {path} derives an invalid name {name!r}")
        self.name = name
        self.path = path


@collaborator
@dataclass(frozen=True)
class SystemArtifactFile:
    """One packaged system artifact on disk. Re-read on every access; nothing is cached."""

    path: Path
    name: str

    @property
    def text(self) -> str:
        return self.path.read_text()


@collaborator
@dataclass(frozen=True)
class PackagedSystemArtifacts:
    """The system-artifact set shipped in this package — one ``.md`` file per name, named
    by its path relative to ``root`` with the extension stripped, so ``garden/finding-format``
    is authored at ``garden/finding-format.md``."""

    root: Path

    @property
    def paths(self) -> list[Path]:  # ast-grep-ignore: bzh:property-delegates
        """Every packaged document's path, sorted so a report over them reads the same way
        twice (mirrors ``PackagedGraphs.paths``) — excluding ``_NEVER_PUBLISHED`` names."""
        return sorted(p for p in self.root.rglob(f"*{_SUFFIX}") if p.name not in _NEVER_PUBLISHED)

    @property
    def files(self) -> list[SystemArtifactFile]:  # ast-grep-ignore: bzh:property-delegates
        files: list[SystemArtifactFile] = []
        for path in self.paths:
            name = path.relative_to(self.root).with_suffix("").as_posix()
            if not is_valid_system_artifact_name(name):
                raise SystemArtifactNameInvalid(name, path)
            files.append(SystemArtifactFile(path=path, name=name))
        return files

    def named(self, name: str) -> SystemArtifactFile | None:
        return next((f for f in self.files if f.name == name), None)


PACKAGED = PackagedSystemArtifacts(Path(__file__).resolve().parent)
