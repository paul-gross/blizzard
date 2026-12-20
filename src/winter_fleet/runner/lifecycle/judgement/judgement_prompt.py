"""The judgement prompt a dead worker is resumed with to elicit its verdict."""

from __future__ import annotations

from dataclasses import dataclass

from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.lifecycle.judgement.checks import ExecutedCheck
from winter_fleet.runner.node_steps.envelope import Envelope


@domain_model
@dataclass(frozen=True)
class JudgementPrompt:
    """One attempt's prompt, over the node and the checks run at its worker's exit."""

    envelope: Envelope
    check_results: list[ExecutedCheck]

    def render(self) -> str:
        """Authored prose, then the checks, then the elicitation.

        The checks ride between so the worker judges against mechanical truth.
        """
        return (self.envelope.judgement_prompt or "") + self.checks_block() + self._elicitation_tail()

    def checks_block(self) -> str:
        """One line per check with its command and ``PASS``/``FAIL``.

        A failed check additionally shows its output tail; a node with no checks adds nothing.
        """
        if not self.check_results:
            return ""
        lines = ["", "", "# Checks (runner-executed at your exit — judge against these, not your recollection):"]
        for r in self.check_results:
            lines.append(f"#   [{'PASS' if r.passed else 'FAIL'}] {r.command}")
            if not r.passed:
                for tail_line in r.output_tail.strip().splitlines():
                    lines.append(f"#       {tail_line}")
        return "\n".join(lines)

    def _elicitation_tail(self) -> str:
        """The engine-generated ``<Choice>`` elicitation; same inert ``#`` framing as the resume messages."""
        lines = ["", "", "# Select exactly one outcome and reply with <Choice>name</Choice>:"]
        for choice in self.envelope.node.choices:
            lines.append(f"#   - {choice.name}: {choice.description}")
        return "\n".join(lines)
