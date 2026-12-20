"""The hub action catalogue — every action a hub node may name, described without its
implementation.

It lives in ``graph`` (``bzh:domain-package-layers``) and is shared; it is a value handed
in, never a global read, so a test can hand its own."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType

from winter_fleet.foundation.flow_outcomes import FlowOutcome
from winter_fleet.foundation.roles import domain_model

# Answers that end a pass without moving the chunk: never authored, never routed, never a
# verdict. A later reserved wait joins this set rather than adding a second rule.
RESERVED_WAITS: frozenset[str] = frozenset({FlowOutcome.PENDING.value, FlowOutcome.AWAITING_MERGE.value})
#: The landing actions' one success answer — the outcome of a turn whose pass landed its submission.
LANDED = FlowOutcome.LANDED.value
#: The landing actions' answer for a branch that no longer merges cleanly onto its base.
CONFLICT = FlowOutcome.CONFLICT.value
#: Answers that send a submission back as routine rework — a step the graph authors to take it up — rather than a
#: failure of the work.
REWORK_ANSWERS: frozenset[str] = frozenset({CONFLICT})
#: The fixed asset name the ``record-findings`` action reads — the one home of the literal.
REVIEW_FINDING_DELTA_ARTIFACT = "review-finding-delta"


class ArtifactFormat(StrEnum):
    """A content format a hub action's arg owes the artifact it names — the shape that artifact must parse
    as. Hub-domain vocabulary; no wire model carries it."""

    FINDING_DELTA = "finding-delta"
    GARDEN_PROPOSAL_CANDIDATES = "garden-proposal-candidates"
    REVIEW_FINDING_DELTA = "review-finding-delta"


@domain_model
@dataclass(frozen=True)
class ActionSpec:
    """One action as graph validation and the executor see it."""

    name: str
    # The keys ``with:`` may carry, and the ones it must.
    args: frozenset[str]
    required_args: frozenset[str]
    # Every choice a pass may answer, reserved waits included.
    answers: frozenset[str]
    # Set only by a test action whose answers are its argument's values.
    answers_from_arg: str | None
    # Whether a visit is handed forge handles and holds its branches.
    lands: bool
    # The format each arg's named artifacts must satisfy, for the args that owe one.
    arg_formats: Mapping[str, ArtifactFormat] = field(default_factory=dict[str, ArtifactFormat])
    # The format of each fixed-name artifact the action reads regardless of its args.
    input_formats: Mapping[str, ArtifactFormat] = field(default_factory=dict[str, ArtifactFormat])

    def answers_for(self, action_args: Mapping[str, tuple[str, ...]]) -> frozenset[str]:
        """The choices a node passing ``action_args`` may be answered with."""
        if self.answers_from_arg is None:
            return self.answers
        return frozenset(action_args.get(self.answers_from_arg, ()))

    def can_wait_for(self, action_args: Mapping[str, tuple[str, ...]]) -> bool:
        """Whether a node passing ``action_args`` can be answered a reserved wait — so it
        may carry poll keys."""
        return bool(self.answers_for(action_args) & RESERVED_WAITS)


@domain_model
@dataclass(frozen=True)
class HubActionCatalogue:
    """The actions a hub knows, keyed by name."""

    specs: Mapping[str, ActionSpec]

    @classmethod
    def of(cls, specs: Iterable[ActionSpec]) -> HubActionCatalogue:
        return cls(MappingProxyType({spec.name: spec for spec in specs}))

    def get(self, name: str) -> ActionSpec | None:
        return self.specs.get(name)

    @property
    def names(self) -> frozenset[str]:
        return frozenset(self.specs)

    def including(self, specs: Iterable[ActionSpec]) -> HubActionCatalogue:
        """This catalogue with ``specs`` added beside its own."""
        return HubActionCatalogue.of([*self.specs.values(), *specs])


LAND = ActionSpec(
    name="land",
    args=frozenset(),
    required_args=frozenset(),
    answers=frozenset(
        {
            LANDED,
            CONFLICT,
            FlowOutcome.FAILURE.value,
            FlowOutcome.INHERITED_FAILURE.value,
            *RESERVED_WAITS,
        }
    ),
    answers_from_arg=None,
    lands=True,
)
RECORD_FINDINGS = ActionSpec(
    name="record-findings",
    args=frozenset(),
    required_args=frozenset(),
    answers=frozenset({"recorded", "invalid", "failure"}),
    answers_from_arg=None,
    lands=False,
    input_formats=MappingProxyType({REVIEW_FINDING_DELTA_ARTIFACT: ArtifactFormat.REVIEW_FINDING_DELTA}),
)
GARDEN_DELIVER = ActionSpec(
    name="garden-deliver",
    args=frozenset({"delta", "proposals"}),
    required_args=frozenset(),
    answers=frozenset({"recorded", "invalid", "invalid-proposals", "failure"}),
    answers_from_arg=None,
    lands=False,
    arg_formats=MappingProxyType(
        {"delta": ArtifactFormat.FINDING_DELTA, "proposals": ArtifactFormat.GARDEN_PROPOSAL_CANDIDATES}
    ),
)
PASS = ActionSpec(
    name="pass",
    args=frozenset(),
    required_args=frozenset(),
    answers=frozenset({"success"}),
    answers_from_arg=None,
    lands=False,
)

SHIPPED_CATALOGUE = HubActionCatalogue.of([LAND, RECORD_FINDINGS, GARDEN_DELIVER, PASS])

# The actions a hub process driven by the end-to-end suites and the crash sweep adds,
# behind both test fences; an installation never mints them.
TEST_ANSWER = ActionSpec(
    name="test.answer",
    args=frozenset({"choice"}),
    required_args=frozenset({"choice"}),
    answers=frozenset(),
    answers_from_arg="choice",
    lands=False,
)
TEST_SEQUENCE = ActionSpec(
    name="test.sequence",
    args=frozenset({"choices"}),
    required_args=frozenset({"choices"}),
    answers=frozenset(),
    answers_from_arg="choices",
    lands=False,
)
TEST_BLOCK = ActionSpec(
    name="test.block",
    args=frozenset({"seconds"}),
    required_args=frozenset({"seconds"}),
    answers=frozenset({"success"}),
    answers_from_arg=None,
    lands=False,
)
TEST_ACTION_SPECS: tuple[ActionSpec, ...] = (TEST_ANSWER, TEST_SEQUENCE, TEST_BLOCK)
