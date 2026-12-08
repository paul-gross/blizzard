"""Which declaration binds a harness id: the one it has, or, among several, the one its configured binary's
``--version`` names. Each composed harness set keeps its selection for its retained invocations, including terminal
work, even when a replacement set becomes current. A version no declaration binds falls to the first, whose health then
refuses it."""

from __future__ import annotations

from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, replace
from typing import Any, Protocol, cast

from blizzard.foundation.roles import collaborator
from blizzard.runner.harness.capability_snapshot import BinaryVersionCache
from blizzard.runner.harness.declaration import HarnessSection, IHarnessDeclaration, IVersionSelectedDeclaration


class IVersionProbe(Protocol):
    """What choosing a declaration asks of a binary: whether it is there to run, and the version it reports."""

    def binary_present(self, binary: str) -> bool: ...

    def observe_version(self, binary: str) -> str | None: ...


class CachedVersionProbe:
    """A binary probe sharing successful evidence with selection, adapters and health."""

    def __init__(self, probe: IVersionProbe, versions: BinaryVersionCache) -> None:
        self._probe = probe
        self._versions = versions

    def binary_present(self, binary: str) -> bool:
        return self._probe.binary_present(binary)

    def observe_version(self, binary: str) -> str | None:
        return self._versions.get(binary, lambda: self._probe.observe_version(binary))


type HarnessFamilies = Mapping[str, Sequence[IHarnessDeclaration[Any]]]


@collaborator
@dataclass(frozen=True)
class BindingSelection:
    """The declaration chosen for each harness id."""

    chosen: Mapping[str, IHarnessDeclaration[Any]]

    @classmethod
    def first(cls, families: HarnessFamilies) -> BindingSelection:
        """Each family's first declaration, chosen with no binary probed."""
        return cls({harness_id: family[0] for harness_id, family in families.items()})

    def of(self, harness_id: str) -> IHarnessDeclaration[Any]:
        return self.chosen[harness_id]


def probed_binary(family: Sequence[IHarnessDeclaration[Any]], section: HarnessSection) -> str:
    """The binary to probe for ``family``: the one choosing among several declarations, else the section's own."""
    if len(family) == 1:
        return section.binary
    return cast(IVersionSelectedDeclaration[Any], family[0]).version_binary(section)


def select_declaration(
    family: Sequence[IHarnessDeclaration[Any]], section: HarnessSection, versions: IVersionProbe
) -> IHarnessDeclaration[Any]:
    """Choose the family's declaration using version evidence when needed; otherwise choose the first.

    The probe may reuse successful evidence; health reports a missing binary."""
    if len(family) == 1 or not section.enabled:
        return family[0]
    binary = probed_binary(family, section)
    if not versions.binary_present(binary):
        return family[0]
    raw = versions.observe_version(binary)
    return _admitted_declaration(family, raw) or family[0]


def _admitted_declaration(
    family: Sequence[IHarnessDeclaration[Any]], raw: str | None
) -> IHarnessDeclaration[Any] | None:
    return next((item for item in family if cast(IVersionSelectedDeclaration[Any], item).admits_version(raw)), None)


@dataclass(frozen=True)
class RecoverySelection:
    selection: BindingSelection
    sections: tuple[HarnessSection, ...]
    pending: frozenset[str]
    forget_binaries: frozenset[str]


def select_recovery_bindings(
    families: HarnessFamilies,
    sections: Sequence[HarnessSection],
    active_ids: Set[str],
    ordinary: BindingSelection,
    versions: IVersionProbe,
) -> RecoverySelection:
    """Select available disabled bindings for active sessions without changing the ordinary sections."""
    chosen = dict(ordinary.chosen)
    recovery_ids: set[str] = set()
    pending: set[str] = set()
    forget: set[str] = set()
    for section in sections:
        harness_id = section.harness_id
        if section.enabled or harness_id not in active_ids:
            continue
        family = families[harness_id]
        binary = probed_binary(family, section)
        if not versions.binary_present(binary):
            continue
        declaration = family[0]
        if len(family) > 1:
            admitted = _admitted_declaration(family, versions.observe_version(binary))
            if admitted is None:
                pending.add(harness_id)
                forget.add(binary)
                continue
            declaration = admitted
        chosen[harness_id] = declaration
        recovery_ids.add(harness_id)
    projection = (
        tuple(
            replace(cast(Any, section), enabled=True) if section.harness_id in recovery_ids else section
            for section in sections
        )
        if recovery_ids
        else ()
    )
    return RecoverySelection(BindingSelection(chosen), projection, frozenset(pending), frozenset(forget))


def select_bindings(
    families: HarnessFamilies, sections: Mapping[str, HarnessSection], versions: IVersionProbe
) -> BindingSelection:
    """Each harness id's chosen declaration, for the parsed ``sections`` by harness id."""
    return BindingSelection(
        {
            harness_id: select_declaration(family, sections[harness_id], versions)
            for harness_id, family in families.items()
        }
    )


__all__ = [
    "BindingSelection",
    "HarnessFamilies",
    "IVersionProbe",
    "RecoverySelection",
    "probed_binary",
    "select_bindings",
    "select_declaration",
    "select_recovery_bindings",
]
