"""How work lands into a repository: what each needs of its forge, and the one rule
a project's repositories are ordered by.

The module sits in ``config``, which imports no other domain package, so the repository record, the configuration
writer's capability check, the actions' requirements, and the ``land`` action all read the same table."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from winter_fleet.foundation.landing_policy import LandingPolicy
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.config.capabilities import Capability
from winter_fleet.hub.domain.config.errors import ConfigFieldError

#: The policy a repository lands by when none is stated — the store's server default too.
DEFAULT_LANDING_POLICY = LandingPolicy.MERGE_ON_CHECKS

#: How long a parked change may wait when its repository states no timeout.
DEFAULT_PARK_TIMEOUT_HOURS = 168

#: The policies a park timeout belongs to; a timeout on a repository landing by any other is refused.
PARKING_POLICIES: frozenset[LandingPolicy] = frozenset({LandingPolicy.PARK})


@domain_model
@dataclass(frozen=True)
class PolicyFacts:
    """Domain properties of a landing policy."""

    watches: bool = False


POLICY_FACTS: Mapping[LandingPolicy, PolicyFacts] = {
    LandingPolicy.PARK: PolicyFacts(watches=True),
    LandingPolicy.FAST_FORWARD: PolicyFacts(),
    LandingPolicy.MERGE_ON_CHECKS: PolicyFacts(),
}


@domain_model
@dataclass(frozen=True)
class PolicyCapabilities:
    """What a policy cannot land without, and what it uses when its forge offers it."""

    requires: frozenset[Capability]
    uses: frozenset[Capability] = frozenset()


POLICY_CAPABILITIES: Mapping[LandingPolicy, PolicyCapabilities] = {
    LandingPolicy.PARK: PolicyCapabilities(requires=frozenset({Capability.CHANGES_OPEN, Capability.CHANGES_READ})),
    LandingPolicy.FAST_FORWARD: PolicyCapabilities(
        requires=frozenset({Capability.REFS_READ, Capability.COMPARE, Capability.CHECKS_READ, Capability.REFS_ADVANCE}),
        uses=frozenset(
            {Capability.REFS_CREATE, Capability.REFS_DELETE, Capability.BRANCHES_MERGE, Capability.CHECKS_RERUN}
        ),
    ),
    LandingPolicy.MERGE_ON_CHECKS: PolicyCapabilities(
        requires=frozenset(
            {
                Capability.REFS_READ,
                Capability.COMPARE,
                Capability.CHANGES_OPEN,
                Capability.CHANGES_READ,
                Capability.CHANGES_UPDATE_FROM_BASE,
                Capability.CHANGES_MERGE_MERGE,
                Capability.CHECKS_READ,
            }
        ),
        uses=frozenset({Capability.CHECKS_RERUN}),
    ),
}


class ForgeCapabilityMissing(ConfigFieldError):
    """A repository's policy needs capabilities its forge does not offer; names each one, the policy, and the forge."""

    code = "forge_capability_missing"

    def __init__(
        self, policy: LandingPolicy, forge: str, missing: Iterable[Capability], *, credential: str | None = None
    ) -> None:
        self.missing = tuple(sorted(missing))
        self.credential = credential
        names = ", ".join(self.missing)
        through = "" if credential is None else f" through credential {credential}"
        super().__init__("landing_policy", f"policy {policy} needs {names}, which forge {forge} doesn't offer{through}")


def parse_policy(raw: str) -> LandingPolicy:
    """:class:`ConfigFieldError` on ``landing_policy`` when ``raw`` names no policy."""
    try:
        return LandingPolicy(raw)
    except ValueError:
        known = ", ".join(policy.value for policy in LandingPolicy)
        raise ConfigFieldError("landing_policy", f"unknown policy {raw!r}; expected one of {known}") from None


def missing_capabilities(policy: LandingPolicy, offered: frozenset[Capability]) -> frozenset[Capability]:
    """The capabilities ``policy`` requires that ``offered`` lacks — empty when a forge offering them honours it."""
    return POLICY_CAPABILITIES[policy].requires - offered


def require_offered(
    policy: LandingPolicy, offered: frozenset[Capability], *, forge: str, credential: str | None = None
) -> None:
    """:class:`ForgeCapabilityMissing` when ``offered`` — what ``forge`` offers, through ``credential`` when one is
    named — lacks any capability ``policy`` requires."""
    missing = missing_capabilities(policy, offered)
    if missing:
        raise ForgeCapabilityMissing(policy, forge, missing, credential=credential)


def landing_sort_key(position: float | None, slug: str) -> tuple[bool, float, str]:
    """Where a repository sorts in its project's landing order: position ascending, unranked after every ranked one,
    and any tie — unranked among themselves, or a shared number — by slug."""
    return (position is None, 0.0 if position is None else position, slug)
