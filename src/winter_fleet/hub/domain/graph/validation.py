"""Mint-time graph validation.

The rules a graph passes before it is minted immutable: errors reject the
definition, warnings mint it flagged. Pure domain logic over an already-parsed
:class:`GraphDoc` (``bzh:domain-core``) — no filesystem, no framework. Reachability is
a warning, not an error: cycles are intentional and retries escape to escalation."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Collection
from dataclasses import dataclass, field

from winter_fleet import __version__ as HUB_VERSION
from winter_fleet.foundation.check_definitions import valid_check_slug
from winter_fleet.foundation.node_steps import Executor, JudgedBy, SessionMode
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.artifact.model import is_valid_graph_artifact_name
from winter_fleet.hub.domain.graph.actions import RESERVED_WAITS, HubActionCatalogue
from winter_fleet.hub.domain.graph.harnesses import harness_problems
from winter_fleet.hub.domain.graph.model import (
    HUB_DEFAULT_FAILURE_CHOICE,
    RESERVED_ESCALATE,
    RESERVED_TERMINAL,
    SESSION_LEGAL_FORMS,
    ChoiceDoc,
    ChoiceTarget,
    Graph,
    GraphDoc,
    NodeDoc,
    RetriesExhausted,
    SessionDecl,
)

# A filename's trailing extension. Bounded at 8 characters so a long dotted token — a
# version string, a sentence-ending abbreviation — is not read as one.
_FILE_EXTENSION = re.compile(r"\.[A-Za-z0-9]{1,8}$")

# The largest value an ``INTEGER`` column holds on every backend.
_MAX_STORED_INTEGER = 2_147_483_647


def _is_uninlined_file_reference(content: str) -> bool:
    """An ``artifacts:`` value that still reads as a bare path — one whitespace-free token, no
    URL scheme, carrying either a ``/`` separator or a filename extension. Baked content is prose
    carrying whitespace, so no real artifact fits the shape; the shape survives only when nothing
    inlined it. One residual hole, deliberate: an extension-less lone token (``notes``) is
    indistinguishable from one-word content, so it passes."""
    if content.split() != [content] or "://" in content:
        return False
    return "/" in content or bool(_FILE_EXTENSION.search(content))


def _escapes_workdir(path: str) -> bool:
    """Whether ``path``, joined onto a workdir, names somewhere outside it — judged by path syntax alone."""
    if posixpath.isabs(path):
        return True
    return posixpath.normpath(path).split("/")[0] == ".."


class GraphValidationError(Exception):
    """A graph definition failed mint-time validation — the 422 carrier."""

    def __init__(self, result: ValidationResult) -> None:
        super().__init__("; ".join(result.errors) or "graph validation failed")
        self.result = result


@domain_model
@dataclass(frozen=True)
class ValidationResult:
    """The outcome of validating a graph definition."""

    errors: list[str] = field(default_factory=list[str])
    warnings: list[str] = field(default_factory=list[str])

    @property
    def ok(self) -> bool:  # ast-grep-ignore: bzh:property-delegates
        """True when no error rejects the definition (warnings still mint)."""
        return not self.errors


@domain_model
@dataclass(frozen=True)
class Validator:
    """A parsed graph run against its structural rules.

    :meth:`of` does the running; the instance it returns carries what was found."""

    doc: GraphDoc
    catalogue: HubActionCatalogue
    node_names: set[str]
    session_names: set[str]
    errors: list[str] = field(default_factory=list[str])
    warnings: list[str] = field(default_factory=list[str])

    @classmethod
    def of(cls, doc: GraphDoc, catalogue: HubActionCatalogue) -> Validator:
        validator = cls(doc, catalogue, {n.name for n in doc.nodes}, set(doc.sessions))
        validator._check()
        return validator

    @property
    def result(self) -> ValidationResult:
        return ValidationResult(errors=self.errors, warnings=self.warnings)

    def require_valid(self) -> ValidationResult:
        """The result of a definition that may mint — :class:`GraphValidationError` when any
        error rejects it; its warnings still ride along."""
        result = self.result
        if not result.ok:
            raise GraphValidationError(result)
        return result

    def _check(self) -> None:
        self._check_entry()
        self._check_reserved_names()
        self._check_sessions()
        self._check_artifacts()
        self._check_marks()
        shell_names = {node.name for node in self.doc.nodes if node.mode == "shell"}
        for node in self.doc.nodes:
            if node.session_source in shell_names:
                self.errors.append(f"node `{node.name}`: `session` cannot reference shell node `{node.session_source}`")
            if node.judgement is not None:
                for choice in node.judgement.choices:
                    if choice.to in shell_names and choice.prompt_addendum is not None:
                        self.errors.append(
                            f"node `{node.name}` choice `{choice.name}`: `prompt_addendum` cannot target "
                            f"shell node `{choice.to}`"
                        )
            check = NodeCheck.of(
                node, catalogue=self.catalogue, node_names=self.node_names, session_names=self.session_names
            )
            self.errors.extend(check.errors)
        self.errors.extend(SessionSharing.of(self.doc).errors)
        self.warnings.extend(Reachability.of(self.doc).warnings)

    def _check_reserved_names(self) -> None:
        if RESERVED_ESCALATE in self.node_names:
            self.errors.append(f"node `{RESERVED_ESCALATE}`: the name is reserved for the escalation target")

    def _check_marks(self) -> None:
        self.errors.extend(
            f"end `{name}`: {mark.refusal}" for name, mark in self.doc.ends.items() if mark.refusal is not None
        )
        if self.doc.mark.refusal is not None:
            self.errors.append(f"graph: {self.doc.mark.refusal}")
        self.errors.extend(
            f"node `{node.name}`: {node.mark.refusal}" for node in self.doc.nodes if node.mark.refusal is not None
        )

    def _check_entry(self) -> None:
        if self.doc.entry not in self.node_names:
            self.errors.append(f"entry `{self.doc.entry}` does not name an existing node")

    def _check_sessions(self) -> None:
        """A session name and a node name share one reference namespace, so a
        collision would make a node's own lineage silently unreachable."""
        for name, decl in self.doc.sessions.items():
            if name in self.node_names:
                self.errors.append(
                    f"session `{name}`: a session name may not collide with a node name — "
                    f"`resume:{name}` would resolve to the session and never the node"
                )
            self._check_decl(name, decl)

    def _check_decl(self, name: str, decl: SessionDecl) -> None:
        for entry in decl.model:
            if not entry:
                self.errors.append(f"session `{name}`: `model` entries must be non-empty strings")
        # Non-empty only: the `effort`/`compaction_window` vocabulary is the adapter's to
        # recognize (``bzh:one-owner``), same as `effort`.
        if decl.effort is not None and not decl.effort.strip():
            self.errors.append(f"session `{name}`: `effort` must be a non-empty string")
        if decl.compaction_window is not None and not decl.compaction_window.strip():
            self.errors.append(f"session `{name}`: `compaction_window` must be a non-empty string")
        self._check_harnesses(name, decl.harnesses)
        rotate = decl.rotate
        if rotate is None:
            return
        for field_name, value in (
            ("max_context_tokens", rotate.max_context_tokens),
            ("max_transcript_bytes", rotate.max_transcript_bytes),
            ("max_invocations", rotate.max_invocations),
        ):
            if value is not None and value <= 0:
                self.errors.append(f"session `{name}`: `rotate.{field_name}` must be a positive number")

    def _check_harnesses(self, name: str, harnesses: list[str]) -> None:
        """An authored empty list is rejected earlier, at parse. Each entry is judged by the
        shared rule so every blank and duplicate is reported, not just the first."""
        for problem in harness_problems(harnesses):
            if problem.reason == "blank":
                self.errors.append(
                    f"session `{name}`: `harnesses` entries must be non-empty strings "
                    f"— entry {problem.position} is blank"
                )
            else:
                self.errors.append(
                    f"session `{name}`: `harnesses` entries must be unique — duplicate `{problem.entry}`"
                )

    def _check_artifacts(self) -> None:
        """Every graph-scoped `artifacts:` name is legal, collides with no node's `produces:`
        name — both scopes are retrieved through the one artifact CLI, so a shared name would be
        genuinely ambiguous, not a legal shadow — and carries content rather than an unresolved
        file path."""
        produces_names = {spec.name for node in self.doc.nodes for spec in node.outputs()}
        for name, content in self.doc.artifacts.items():
            if not is_valid_graph_artifact_name(name):
                self.errors.append(
                    f"artifact `{name}`: name must be alphanumerics with internal `-`, `_`, `.` only "
                    f"— non-empty, no leading/trailing separator, no two separators in a row, no `/`"
                )
            if name in produces_names:
                self.errors.append(f"artifact `{name}`: collides with a node's `produces:` name")
            # A definition arriving with no directory to resolve against would otherwise bake the
            # path itself as the content and serve it to workers as the artifact.
            if _is_uninlined_file_reference(content):
                self.errors.append(
                    f"artifact `{name}`: value `{content}` is a file path, not content — a definition "
                    f"posted without a directory to resolve against must carry the file's text inline"
                )


@domain_model
@dataclass(frozen=True)
class NodeCheck:
    """One node run against the rules its executor, judgement, checks, and session imply."""

    node: NodeDoc
    catalogue: HubActionCatalogue
    node_names: set[str]
    session_names: set[str]
    errors: list[str] = field(default_factory=list[str])

    @classmethod
    def of(
        cls, node: NodeDoc, *, catalogue: HubActionCatalogue, node_names: set[str], session_names: set[str]
    ) -> NodeCheck:
        check = cls(node, catalogue, node_names, session_names)
        check._check()
        return check

    def _check(self) -> None:
        if self.node.executor is Executor.HUB and self.node.mode is not None:
            self.errors.append(f"hub node `{self.node.name}`: `mode` is only legal on runner nodes")
        if self.node.mode == "shell":
            self._check_shell()
        else:
            self._check_run()
            self._check_action()
            self._check_poll()
            self._check_judgement_kind()
            self._check_checks_gating()
        self._check_reserved_waits()
        self._check_choice_targets()
        self._check_session_ref()
        self._check_retries()
        self._check_hub_overrides()
        self._check_ci_reruns()
        self._check_time_limit()
        self._check_nudges()
        self._check_acts_on_hub()
        self._check_retired_keys()

    def _check_nudges(self) -> None:
        node = self.node
        if node.nudges is None:
            return
        if node.executor is Executor.HUB:
            self.errors.append(f"hub node `{node.name}`: `nudges` is only legal on runner nodes")
        elif not 0 <= node.nudges <= _MAX_STORED_INTEGER:
            self.errors.append(f"node `{node.name}`: `nudges` must be from 0 to {_MAX_STORED_INTEGER}")

    def _check_acts_on_hub(self) -> None:
        # A shell node's is refused with its other forbidden keys.
        node = self.node
        if not node.acts_on_hub:
            return
        if node.executor is Executor.HUB:
            self.errors.append(f"hub node `{node.name}`: `acts_on_hub` is only legal on a runner node in agent mode")
        elif node.is_gate():
            self.errors.append(f"node `{node.name}`: `acts_on_hub` is not legal on a human-judged (gate) node")

    def _check_shell(self) -> None:
        node = self.node
        where = f"shell node `{node.name}`"
        for key in node.forbidden_shell_fields:
            self.errors.append(f"{where}: must not declare `{key}`")
        for index, item in enumerate(node.checks):
            name = item if isinstance(item, str) else item.slug
            if not valid_check_slug(name):
                self.errors.append(f"{where}: `checks[{index}]` must be a check slug, got {name!r}")
        if node.checks_timeout is not None and node.checks_timeout <= 0:
            self.errors.append(f"{where}: `checks_timeout` must be a positive integer")
        judgement = node.judgement
        if judgement is None or judgement.by is not JudgedBy.WORKER:
            self.errors.append(f"{where}: `judgement` must be by `worker`")
        if judgement is None or {choice.name for choice in judgement.choices} != {"pass", "fail"}:
            self.errors.append(f"{where}: `judgement.choices` must be exactly `pass` and `fail`")

    def _check_time_limit(self) -> None:
        node, limit = self.node, self.node.time_limit_seconds
        if limit is None:
            return
        if node.executor is Executor.HUB:
            self.errors.append(f"hub node `{node.name}`: `time_limit_seconds` is only legal on runner nodes")
        if not 0 < limit <= _MAX_STORED_INTEGER:
            self.errors.append(
                f"node `{node.name}`: `time_limit_seconds` must be a positive number of seconds, "
                f"at most {_MAX_STORED_INTEGER}"
            )

    def _check_run(self) -> None:
        # Refused here, at mint, rather than in parsing, so a stored version that carried
        # `run:` stays readable and carries over onto its action.
        node = self.node
        if not node.names_run:
            return
        if node.executor is Executor.HUB:
            self.errors.append(f"hub node `{node.name}`: `run:` is retired — name an `action:` in its place")
        else:
            self.errors.append(f"node `{node.name}`: `run:` is only legal on a hub node (`executor: hub`)")

    def _check_action(self) -> None:
        """A hub node names a catalogued ``action:``, ``with:`` carries only its declared string
        arguments and every required one, and the node authors a choice for every answer that is not a reserved wait."""
        node = self.node
        if node.executor is not Executor.HUB:
            if node.action is not None:
                self.errors.append(f"node `{node.name}`: `action:` is only legal on a hub node (`executor: hub`)")
            if node.action_args or node.malformed_action_args:
                self.errors.append(f"node `{node.name}`: `with:` is only legal on a hub node (`executor: hub`)")
            return
        if node.action is None:
            if not node.names_run:
                self.errors.append(f"hub node `{node.name}`: a hub node must name an `action:`")
            if node.action_args or node.malformed_action_args:
                self.errors.append(f"hub node `{node.name}`: `with:` is only legal on a node that names an `action:`")
            return
        spec = self.catalogue.get(node.action)
        if spec is None:
            self.errors.append(
                f"hub node `{node.name}`: unknown action `{node.action}` — expected one of "
                f"{sorted(self.catalogue.names)}"
            )
            return
        for key in node.malformed_action_args:
            self.errors.append(f"hub node `{node.name}`: `with.{key}` must be a string or a list of strings")
        for key in sorted(set(node.action_args) - spec.args):
            self.errors.append(f"hub node `{node.name}`: action `{spec.name}` declares no argument `{key}`")
        for key in sorted(spec.required_args - set(node.action_args) - set(node.malformed_action_args)):
            self.errors.append(f"hub node `{node.name}`: action `{spec.name}` requires argument `with.{key}`")
        authored = {c.name for c in node.judgement.choices} if node.judgement is not None else set[str]()
        for answer in sorted(spec.answers_for(node.action_args) - RESERVED_WAITS - authored):
            self.errors.append(
                f"hub node `{node.name}`: action `{spec.name}` can answer `{answer}`, which the node authors no "
                f"choice for"
            )

    def _check_reserved_waits(self) -> None:
        # A reserved wait ends a pass without moving the chunk, so no node routes one.
        if self.node.judgement is None:
            return
        for choice in self.node.judgement.choices:
            if choice.name in RESERVED_WAITS:
                self.errors.append(
                    f"node `{self.node.name}` choice `{choice.name}`: `{choice.name}` is a reserved wait and may "
                    f"not be authored as a choice"
                )

    def _check_poll(self) -> None:
        """The pending-poll cadence (#66) is legal only on a hub node that can wait — one whose
        action can answer a reserved wait."""
        node = self.node
        interval, timeout = node.poll_interval_seconds, node.poll_timeout_seconds
        if (interval is not None or timeout is not None) and not self._can_wait():
            self.errors.append(
                f"node `{node.name}`: `poll_interval`/`poll_timeout` are only legal on a hub command node that can "
                f"wait (an `action:` that can answer a reserved wait)"
            )
        if interval is not None and interval <= 0:
            self.errors.append(f"node `{node.name}`: `poll_interval` must be a positive number of seconds")
        if timeout is not None and timeout <= 0:
            self.errors.append(f"node `{node.name}`: `poll_timeout` must be a positive number of seconds")
        if interval is not None and timeout is not None and timeout < interval:
            self.errors.append(f"node `{node.name}`: `poll_timeout` must be >= `poll_interval`")

    def _check_hub_overrides(self) -> None:
        node = self.node
        for key, value in (
            ("stuck_after", node.stuck_after),
            ("park_poll_floor_seconds", node.park_poll_floor_seconds),
            ("action_timeout_seconds", node.action_timeout_seconds),
        ):
            if value is None:
                continue
            if node.executor is not Executor.HUB:
                self.errors.append(f"node `{node.name}`: `{key}` is only legal on a hub node (`executor: hub`)")
            elif not 0 < value <= _MAX_STORED_INTEGER:
                self.errors.append(f"hub node `{node.name}`: `{key}` must be from 1 to {_MAX_STORED_INTEGER}")

    def _check_ci_reruns(self) -> None:
        node = self.node
        if node.ci_reruns is None:
            return
        if node.executor is not Executor.HUB:
            self.errors.append(f"node `{node.name}`: `ci_reruns` is only legal on a hub node (`executor: hub`)")
        elif not 0 <= node.ci_reruns <= _MAX_STORED_INTEGER:
            self.errors.append(f"hub node `{node.name}`: `ci_reruns` must be from 0 to {_MAX_STORED_INTEGER}")

    def _can_wait(self) -> bool:
        node = self.node
        if not node.is_hub_command_node or node.action is None:
            return False
        spec = self.catalogue.get(node.action)
        return spec is not None and spec.can_wait_for(node.action_args)

    def _check_judgement_kind(self) -> None:
        node, judgement = self.node, self.node.judgement
        if node.executor is Executor.RUNNER:
            if judgement is None:
                self.errors.append(f"node `{node.name}`: a runner node must declare a judgement")
            elif judgement.by is JudgedBy.WORKER and not judgement.prompt:
                self.errors.append(f"node `{node.name}`: a worker-judged node must declare `judgement.prompt`")
            elif judgement.by is JudgedBy.HUMAN and judgement.prompt:
                self.errors.append(
                    f"node `{node.name}`: a human-judged (gate) node must not declare `judgement.prompt`"
                )
        elif node.executor is Executor.HUB:
            # The generic hub command node (#65, #67) — structurally agentless: no prompt, no
            # worker judgement prose, no in-session checks.
            if node.prompt is not None:
                self.errors.append(f"hub node `{node.name}`: a hub command node must not declare `prompt`")
            if node.checks:
                self.errors.append(f"hub node `{node.name}`: a hub command node must not declare `checks`")
            if judgement is not None and judgement.prompt:
                self.errors.append(f"hub node `{node.name}`: a hub command node must not declare `judgement.prompt`")
            if judgement is not None and judgement.by is JudgedBy.HUMAN:
                self.errors.append(f"hub node `{node.name}`: a hub executor cannot have a human judgement")
            if judgement is None:
                self.errors.append(
                    f"hub node `{node.name}`: a hub command node must declare a judgement "
                    f"(its outcome choices — at least the edges its commands route)"
                )
            elif all(c.name != HUB_DEFAULT_FAILURE_CHOICE for c in judgement.choices):
                self.errors.append(
                    f"hub node `{node.name}`: a hub command node must author the reserved "
                    f"`{HUB_DEFAULT_FAILURE_CHOICE}` choice — a nonzero exit, a refusal, or a poll timeout "
                    f"routes it"
                )

    def _check_checks_gating(self) -> None:
        """``checks_cwd``, ``checks_timeout``, and ``requires_checks`` are all meaningless
        without a ``checks:`` list to run."""
        node = self.node
        if not node.checks:
            if node.checks_cwd is not None:
                self.errors.append(f"node `{node.name}`: `checks_cwd` is only legal on a node that declares `checks:`")
            if node.checks_timeout is not None:
                self.errors.append(
                    f"node `{node.name}`: `checks_timeout` is only legal on a node that declares `checks:`"
                )
        if node.checks_cwd is not None and _escapes_workdir(node.checks_cwd):
            self.errors.append(
                f"node `{node.name}`: `checks_cwd` must be a relative path inside the checks base, "
                f"got `{node.checks_cwd}`"
            )
        if node.checks_timeout is not None and node.checks_timeout <= 0:
            self.errors.append(f"node `{node.name}`: `checks_timeout` must be a positive number of seconds")
        if node.judgement is None:
            return
        for choice in node.judgement.choices:
            if not choice.requires_checks:
                continue
            if not node.checks:
                self.errors.append(
                    f"node `{node.name}` choice `{choice.name}`: `requires_checks` is only legal on a "
                    f"choice whose node declares `checks:`"
                )
            # A gate node's exit is a person's signoff — the checks gate never runs there,
            # so `requires_checks` would be inert and misleading.
            if node.judgement.by is JudgedBy.HUMAN:
                self.errors.append(
                    f"node `{node.name}` choice `{choice.name}`: `requires_checks` is not legal on a "
                    f"human-judged (gate) node"
                )

    def _check_choice_targets(self) -> None:
        """Every choice needs a description and a ``to`` that resolves: a same-graph node
        name, the reserved terminal, or a well-formed ``graph:<name>`` target."""
        node = self.node
        if node.judgement is None:
            return
        for choice in node.judgement.choices:
            if not choice.description:
                self.errors.append(f"node `{node.name}` choice `{choice.name}`: missing `description`")
            if choice.to is None:
                self.errors.append(f"node `{node.name}` choice `{choice.name}`: missing `to`")
                continue
            target = ChoiceTarget.of(choice.to)
            self._check_target_carriage(choice, target)
            if target.malformed:
                self.errors.append(
                    f"node `{node.name}` choice `{choice.name}`: malformed cross-graph target "
                    f"`to: {choice.to}` — expected `graph:<name>`"
                )
            elif target.node == RESERVED_ESCALATE:
                if node.executor is Executor.HUB:
                    self.errors.append(
                        f"hub node `{node.name}` choice `{choice.name}`: `to: {RESERVED_ESCALATE}` is only legal on a "
                        f"runner node — a hub node's outcomes route through the hub's own causes"
                    )
            elif target.node is not None and target.node != RESERVED_TERMINAL and target.node not in self.node_names:
                self.errors.append(
                    f"node `{node.name}` choice `{choice.name}`: `to: {choice.to}` resolves to no node "
                    f"(and is not the reserved terminal `{RESERVED_TERMINAL}` or the reserved "
                    f"escalation `{RESERVED_ESCALATE}`)"
                )

    def _check_target_carriage(self, choice: ChoiceDoc, target: ChoiceTarget) -> None:
        """What a choice may carry along its target: a migration's ``model`` is one non-empty name, and
        only a same-graph edge carries arrival context."""
        where = f"node `{self.node.name}` choice `{choice.name}`"
        if target.graph is not None and choice.model is not None and not choice.model.strip():
            self.errors.append(f"{where}: `model` must be a non-empty string")
        if choice.prompt_addendum is not None and (target.graph is not None or target.node == RESERVED_ESCALATE):
            self.errors.append(
                f"{where}: `prompt_addendum` is not legal on `to: {choice.to}` — nothing arrives along it to carry it"
            )

    def _check_session_ref(self) -> None:
        """``resume:<name>`` resolves declared-session-first, node-second; ``fresh:<name>``
        resolves against sessions only."""
        node = self.node
        if node.session_malformed:
            self.errors.append(f"node `{node.name}`: malformed session value — expected {SESSION_LEGAL_FORMS}")
        elif node.session_source is None:
            pass
        elif node.session is SessionMode.FRESH:
            if node.session_source not in self.session_names:
                self.errors.append(
                    f"node `{node.name}`: session `fresh:{node.session_source}` names no declared session "
                    f"(`fresh:<name>` must name a `sessions:` entry, never a node)"
                )
        elif node.session_source not in self.session_names and node.session_source not in self.node_names:
            self.errors.append(
                f"node `{node.name}`: session `resume:{node.session_source}` names neither a declared "
                f"session nor a node"
            )

    def _check_retries(self) -> None:
        # The retry escape hatch, when present, is the only legal exhaustion target.
        node = self.node
        if node.retries_exhausted is not None and node.retries_exhausted != RetriesExhausted.ESCALATE.value:
            self.errors.append(
                f"node `{node.name}`: retries.exhausted must be `{RetriesExhausted.ESCALATE.value}`, "
                f"got `{node.retries_exhausted}`"
            )

    def _check_retired_keys(self) -> None:
        # Refused here, at mint, rather than in parsing, so a stored version that carried the
        # key stays readable.
        for key in self.node.retired_keys:
            self.errors.append(
                f"node `{self.node.name}`: retired key `{key}` — this hub (Winter Fleet {HUB_VERSION}) no longer "
                "accepts it"
            )


@domain_model
@dataclass(frozen=True)
class Reachability:
    """What the entry reaches over the adjacency every node's authored choices imply.

    No node name is privileged (#67); a cross-graph target is an exit *out*
    of this graph, so like the terminal it contributes no intra-graph adjacency; an escalation
    reaches no node and satisfies no path to the terminal."""

    entry: str
    node_names: set[str]
    edges: dict[str, set[str]]

    @classmethod
    def of(cls, doc: GraphDoc) -> Reachability:
        edges: dict[str, set[str]] = {n.name: set() for n in doc.nodes}
        for node in doc.nodes:
            if node.judgement is None:
                continue
            for choice in node.judgement.choices:
                if choice.to is not None and ChoiceTarget.of(choice.to).node not in (None, RESERVED_ESCALATE):
                    edges[node.name].add(choice.to)
        return cls(doc.entry, set(edges), edges)

    @property
    def warnings(self) -> list[str]:  # ast-grep-ignore: bzh:property-delegates
        if self.entry not in self.node_names:
            return []  # an entry error already fired; reachability is meaningless
        warnings = [
            f"node `{name}` is unreachable from entry `{self.entry}`"
            for name in sorted(self.node_names - self.reached())
        ]
        if RESERVED_TERMINAL not in self.reached(include_terminal=True):
            warnings.append(f"no path from entry `{self.entry}` to the terminal `{RESERVED_TERMINAL}`")
        return warnings

    def reached(self, *, include_terminal: bool = False) -> set[str]:
        seen: set[str] = set()
        stack = [self.entry]
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            for target in self.edges.get(current, set()):
                if target == RESERVED_TERMINAL and not include_terminal:
                    continue
                stack.append(target)
        return seen


@domain_model
@dataclass(frozen=True)
class SessionSharing:
    """The pairs of nodes one session can pass between, held to agreeing on ``acts_on_hub``.

    Only direct pairs are needed: every node along a chain of resumes has a value of its own, so a chain
    joining two nodes that differ holds a direct pair that differs."""

    nodes: dict[str, NodeDoc]
    #: Each pair in definition order, to how its session passes.
    pairs: dict[tuple[str, str], str]

    @classmethod
    def of(cls, doc: GraphDoc) -> SessionSharing:
        nodes = {node.name: node for node in doc.nodes if node.runs_agent()}
        order = {name: position for position, name in enumerate(nodes)}
        pairs: dict[tuple[str, str], str] = {}

        def share(one: str, other: str, how: str) -> None:
            first, second = sorted((one, other), key=order.__getitem__)
            if first != second:
                pairs.setdefault((first, second), how)

        pools: dict[str, list[str]] = {}
        arrivals = _session_arrivals(doc, nodes)
        for name, node in nodes.items():
            source = node.session_source
            if node.session_malformed:
                continue
            if source is not None and source in doc.sessions:
                for member in pools.setdefault(source, []):
                    share(member, name, f"both use the declared session `{source}`")
                pools[source].append(name)
            elif node.session is SessionMode.FRESH:
                continue
            elif source is None:
                for earlier in arrivals[name]:
                    share(earlier, name, f"`{name}` resumes the chunk's latest session, which `{earlier}` can leave")
            elif source in nodes:
                share(source, name, f"`{name}` resumes `{source}`")
        return cls(nodes, pairs)

    @property
    def errors(self) -> list[str]:  # ast-grep-ignore: bzh:property-delegates
        errors: list[str] = []
        for (first, second), how in self.pairs.items():
            if self.nodes[first].acts_on_hub == self.nodes[second].acts_on_hub:
                continue
            acting, other = (first, second) if self.nodes[first].acts_on_hub else (second, first)
            errors.append(
                f"node `{acting}` sets `acts_on_hub` and can share a session with node `{other}`, which does not: "
                f"{how} — give them separate sessions"
            )
        return errors


def _session_arrivals(doc: GraphDoc, agents: Collection[str]) -> dict[str, list[str]]:
    """For each node, the agent nodes whose session can be the chunk's latest on arrival: those with a path to it
    through only nodes that run no agent, and so leave no session of their own."""
    targets = Reachability.of(doc).edges
    arrivals: dict[str, list[str]] = {name: [] for name in targets}
    for agent in agents:
        seen: set[str] = set()
        stack = list(targets[agent])
        while stack:
            current = stack.pop()
            if current in seen or current not in targets:
                continue
            seen.add(current)
            arrivals[current].append(agent)
            if current not in agents:
                stack.extend(targets[current])
    return arrivals


def acts_on_hub_warnings(doc: GraphDoc, *, agent_access: bool) -> list[str]:
    """A warning naming every node that acts on the hub while the flag that gives it access is off."""
    names = [f"`{node.name}`" for node in doc.nodes if node.acts_on_hub]
    if agent_access or not names:
        return []
    return [
        f"`acts_on_hub` has no effect yet on {', '.join(names)}: the `agent-access` flag is off, so each runs as a "
        f"node that does not act on the hub"
    ]


def cross_graph_warnings(graph: Graph, *, enabled_names: Collection[str]) -> list[str]:
    """A warning per distinct ``graph:<name>`` target naming no enabled graph — never an error:
    the target resolves by name at apply time, so one not minted yet is legal. ``enabled_names``
    holds whichever of :meth:`Graph.cross_graph_targets` resolve to an enabled graph."""
    return [
        f"cross-graph target `{target}` names no enabled graph yet — it will resolve "
        f"when a graph named `{target}` is minted"
        for target in graph.cross_graph_targets()
        if target not in enabled_names
    ]
