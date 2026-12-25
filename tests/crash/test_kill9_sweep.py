"""The kill-9 sweep (``blizzard:crash-sweep``) — MVP acceptance criterion 4.

For each crash point in the registry (``bzh:crash-point-registry``): arms it so the
owning daemon SIGKILLs itself there, restarts unarmed, and asserts invariants stay
green and the chunk lands exactly once. Families the generic scenario can't reach get
a dedicated scenario each. Gated by ``BLIZZARD_CRASH_SWEEP=1``; see ``conftest.py``."""

from __future__ import annotations

import contextlib
import gzip
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from sqlalchemy import Engine, Row, insert, select, update

from tests.crash.flow_graph import landing_graph_yaml
from tests.crash.opencode2 import Service, await_path, await_true, commit_and_declare, ingest, judge, once, script
from tests.crash.opencode2 import graph_yaml as opencode2_graph_yaml
from tests.crash.support import (
    ENV_CRASH_FENCE,
    ENV_CRASH_POINT,
    OPENCODE_SESSION_NAME,
    OWNER,
    REPO,
    REPO_NAME,
    CrashEnv,
    _audit_connection,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.crash.support
    _closure_reason,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.crash.support
    abandon_graph_yaml,
    await_host,
    await_http,
    await_marker,
    build_script,
    checks_graph_yaml,
    daemon_url,
    git_bare,
    graph_yaml,
    intended_migrate_source_yaml,
    land_node,
    leases_for_chunk,
    migrate_hub_source_yaml,
    migrate_hub_target_yaml,
    migrate_source_yaml,
    migrate_target_yaml,
    nudge_graph_yaml,
    opencode_build_script,
    opencode_graph_yaml,
    pre_declare_build_script,
    runner_api,
    runner_socket_api,
    sigint_trap_hang_script,
    start_hub,
    start_runner,
    terminate,
    usage_limited_graph_yaml,
    usage_limited_judge_graph_yaml,
    wait_death,
    wait_for_closure,
    wait_status,
    write_runner_config,
)
from tests.support.child_launch import env_git
from tests.support.config_inputs import init_host, load_host_config, load_hub_config
from tests.support.crash_points import discover_crash_points
from tests.support.file_runners import add_file_runner
from tests.support.fleet_world import BUILD_BRANCH, world_repos
from tests.support.host_files import (
    TEST_WORKSPACE_ID,
    declare_test_workspace,
    load_runner_config,
    with_runner,
)
from tests.support.hub_tokens import opened_hub_token
from tests.support.offline_invariants import offline_violations
from tests.support.opencode2_store import seed_store
from tests.support.otlp_sink import OtlpSink, otlp_sink
from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    SqlAlchemyRunnerStore,
    daemon_store,
    registered_fixture_store,
    runner_store_errors,
)
from tests.support.runner_ingest import RUNNER_TABLES, contents, invariant_violations, seed_runner
from tests.support.runner_join import LIVE_RUNNER_COMMAND, RUNNER_COMMAND, runner_spawn_env
from tests.support.runner_mint import new_mint
from tests.support.scaffolding import (
    create_repositories,
    ensure_fixture_forge,
    fixture_repository,
    hub_scoped,
    read_daemon_log,
    seed_drainable_history,
)
from tests.support.takeover_unit import record_ask_in_unit
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.foundation.node_steps import Executor
from winter_fleet.foundation.runner_token_names import HOST_TOKEN_VARIABLE
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.foundation.tokens import TokenHash
from winter_fleet.hub.config_defaults import DEFAULT_SWEEP_INTERVALS
from winter_fleet.hub.domain.sweeps.names import SweepName
from winter_fleet.hub.domain.tenancy.teardown import DRAIN_BATCH_ROWS
from winter_fleet.hub.store import schema as hub_schema
from winter_fleet.hub.store.scoped import is_tenant_owned
from winter_fleet.hub.tenancy import TenantId
from winter_fleet.runner.environments.internal.basic_provider import BasicWorkspaceProvider
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.opencode.section import OPENCODE_HARNESS_ID
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.hub.internal.http_hub import HttpHostHubClient
from winter_fleet.runner.hub.outbound import COMPLETION_KIND
from winter_fleet.runner.hub.sealed_tokens import StoredTokenState
from winter_fleet.runner.hub.token_file import assigned_token
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.process.internal.linux_process_probe import LinuxProcessProbe
from winter_fleet.runner.store import schema as runner_schema
from winter_fleet.runner.store.wiring import build_host_stores
from winter_fleet.runner.throttle.settings import HoldOrRelease, ThrottleSettings, UtilizationSettings

pytestmark = pytest.mark.crash_sweep

# Enumerated from the registry at collection — no hand-maintained point list (bzh:crash-point-registry).
_ALL_POINTS = [p.name for p in discover_crash_points()]

# RESUME's and abandon's crash points fire only on conditions the generic scenario below
# never creates; each dedicated scenario named in ``_DEDICATED_PREFIXES`` sweeps its own.
_DEDICATED_PREFIXES = (
    "resume.",
    "abandon.",
    "pause.",
    "flow.",
    "action.",
    "migrate.",
    "attach.",
    "nudge.",
    "declare-commit.",
    "checks.",
    "shell.",
    "preempt.",
    "close.",
    "usagelimit.",
    "trace.",
    "leasetrace.",
    "hostlane.",
    "egress.",
    "teardown.",
    "act.",
    "ingest.",
    "hostrunner.",
    "release.",
    "policy.",
    "rebase.",
    "escalate.",
    "answer.",
    "takeover.",
    "opencode2.",
    "binding-recovery.",
)
_RESUME_POINTS = [p for p in _ALL_POINTS if p.startswith("resume.")]
_ABANDON_POINTS = [p for p in _ALL_POINTS if p.startswith("abandon.")]
_PAUSE_POINTS = [p for p in _ALL_POINTS if p.startswith("pause.")]
# `flow.*` fires inside the hub's flow driver and its turns — between a submission, its turn, its pass, its poll
# and its end, and between two tenants' boot recovery. Swept by `test_kill9_at_flow_crash_point`.
_FLOW_POINTS = [p for p in _ALL_POINTS if p.startswith("flow.")]
# `action.*` fires inside the hub's action pass driver, as a pass's effect is written. Swept by
# `test_kill9_at_action_crash_point`.
_ACTION_POINTS = [p for p in _ALL_POINTS if p.startswith("action.")]
# `migrate.*` fires inside the HUB on a cross-graph judgement choice. Swept by
# `test_kill9_at_migrate_crash_point`.
_MIGRATE_POINTS = [p for p in _ALL_POINTS if p.startswith("migrate.")]
# `attach.*` fires on the RUNNER's out-of-band attach endpoint. Swept by
# `test_kill9_at_attach_crash_point`.
_ATTACH_POINTS = [p for p in _ALL_POINTS if p.startswith("attach.")]
# `declare-commit.*` fires on the RUNNER's out-of-band declare endpoint, `attach.*`'s
# sibling. Swept by `test_kill9_at_declare_commit_crash_point`.
_DECLARE_COMMIT_POINTS = [p for p in _ALL_POINTS if p.startswith("declare-commit.")]
# `nudge.*` fires in the RUNNER's ADVANCE step for an unattached `produces:` name. Swept by
# `test_kill9_at_nudge_crash_point`.
_NUDGE_POINTS = [p for p in _ALL_POINTS if p.startswith("nudge.")]
# `checks.*` fires in the RUNNER's ADVANCE step for a node's `checks:` command (#114).
# Swept by `test_kill9_at_checks_crash_point`.
_CHECKS_POINTS = [p for p in _ALL_POINTS if p.startswith("checks.")]
_SHELL_POINTS = [p for p in _ALL_POINTS if p.startswith("shell.")]
# `preempt.*` fires in the RUNNER's PULL step, inside the teardown an operator restart forces
# (#370). Swept by `test_kill9_at_preempt_crash_point`.
_PREEMPT_POINTS = [p for p in _ALL_POINTS if p.startswith("preempt.")]
# `close.*` fires inside the HUB — the close-intent outbox's own enqueue-then-drain
# windows. Swept by `test_kill9_at_close_crash_point`.
_CLOSE_POINTS = [p for p in _ALL_POINTS if p.startswith("close.")]
# `usagelimit.*` fires in the RUNNER's own ADVANCE step, once it classifies an exited worker
# or judge generation as usage-limited. Swept by
# `test_kill9_at_usage_limit_crash_point`.
_USAGE_LIMIT_POINTS = [p for p in _ALL_POINTS if p.startswith("usagelimit.")]
# `trace.*` fires inside the HUB's trace export sweep, between the exporter's acceptance and
# the cursor-row append. Swept by `test_kill9_at_trace_crash_point`.
_TRACE_POINTS = [p for p in _ALL_POINTS if p.startswith("trace.")]
# `leasetrace.*`: the RUNNER's twin of `trace.*`, swept by `test_kill9_at_lease_trace_crash_point`.
_LEASE_TRACE_POINTS = [p for p in _ALL_POINTS if p.startswith("leasetrace.")]
# `hostlane.*`: the RUNNER host's own fact lane, between the hub's answer and the mark recorded; swept by
# `test_kill9_at_host_lane_crash_point`.
_HOST_LANE_POINTS = [p for p in _ALL_POINTS if p.startswith("hostlane.")]
# `egress.*` fires in the HUB's egress sweep; swept by `test_kill9_at_egress_crash_point`.
_EGRESS_POINTS = [p for p in _ALL_POINTS if p.startswith("egress.")]
# `teardown.*` fires inside the HUB's tenant deletion — after its close, between drain batches, and after its drain.
# Swept by `test_kill9_at_teardown_crash_point`.
_TEARDOWN_POINTS = [p for p in _ALL_POINTS if p.startswith("teardown.")]
# `act.*` fires inside the HUB, between a change and the act that records who made it. Swept by
# `test_kill9_at_act_crash_point`.
_ACT_POINTS = [p for p in _ALL_POINTS if p.startswith("act.")]
# `ingest.*` fires inside `winter-fleet runner ingest`, between its store copy, its configuration edits and its removal
# from the source.
_INGEST_POINTS = [p for p in _ALL_POINTS if p.startswith("ingest.")]
# `hostrunner.*` fires inside a running host's add or retire of one of its runners, between the hub's answer, the
# store's write and the host tick that starts or drains it.
_HOSTRUNNER_POINTS = [p for p in _ALL_POINTS if p.startswith("hostrunner.")]
# `release.*` fires once the hub accepts a gate-parked chunk back, between steps or from a usage-limited park.
_RELEASE_POINTS = [p for p in _ALL_POINTS if p.startswith("release.")]
_POLICY_POINTS = [p for p in _ALL_POINTS if p.startswith("policy.")]
_REBASE_POINTS = [p for p in _ALL_POINTS if p.startswith("rebase.")]
# `escalate.*` fires in the RUNNER's one escalating close, which every escalation site goes
# through. Swept by `test_kill9_at_escalate_crash_point` through the retries-exhausted site.
_ESCALATE_POINTS = [p for p in _ALL_POINTS if p.startswith("escalate.")]
# `answer.*` fires in the RUNNER's `_wake` when ON_ANSWER reaches it. Swept by
# `test_kill9_at_answer_crash_point`.
_ANSWER_POINTS = [p for p in _ALL_POINTS if p.startswith("answer.")]
_TAKEOVER_POINTS = [p for p in _ALL_POINTS if p.startswith("takeover.")]
_BINDING_RECOVERY_POINTS = [p for p in _ALL_POINTS if p.startswith("binding-recovery.")]
_GENERIC_POINTS = [p for p in _ALL_POINTS if not p.startswith(_DEDICATED_PREFIXES)]

# A representative CI subset, one point per family, run as a bounded-runtime gate under
# `BLIZZARD_CRASH_SWEEP_CI=1`; the full sweep is the local/`release`-workflow command.
_CI_SUBSET = (
    "reap.after-expire",
    "pull.after-flush",
    "fill.after-bind.before-claim",
    "spawn.after-lease-mint.before-spawn",
    # The two-phase spawn's three windows: recovery-critical enough to earn their own CI coverage.
    "spawn.after-launch.before-provisional-record",
    "spawn.after-provisional-record.before-identity",
    "spawn.after-identity.before-session-record",
    "advance.after-buffer.before-flush",
    "flush.after-submit.before-ack",
    # `claim.*` is a boundary family within `_GENERIC_POINTS`; a family's lone
    # member is its own CI representative.
    "claim.after-persist.before-response",
    # `transcript.*`: reachable here with no dedicated scenario — every
    # lease closure enqueues a final marker regardless of `[transcripts] ship`.
    "transcript.after-submit.before-ack",
)

# The resume CI subset: the recovery-critical kill-first window, bounding wall time
# (each resume case restarts the runner twice).
_RESUME_CI_SUBSET = ("resume.after-kill.before-reattach",)

# The abandon CI subset, bounding wall time at one case for a two-member family:
# `after-release.before-closure` is the strictly-later state of this same scenario, so the earlier
# window is the wider arm. The full sweep runs both; only CI drops one.
_ABANDON_CI_SUBSET = ("abandon.after-kill.before-release",)

# The pause CI subset (#46): the family's lone point, the regression fence on the
# issue's central bug.
_PAUSE_CI_SUBSET = ("pause.after-interrupt.before-park",)

# The flow CI subset: a pending poll killed before its transaction commits, the window boot recovery most often meets.
_FLOW_CI_SUBSET = ("flow.after-poll.before-turn-end",)
_ACTION_CI_SUBSET = ("action.after-effect.before-write",)

# The migrate CI subset (#90): the family's lone member is its own CI representative.
_MIGRATE_CI_SUBSET = ("migrate.after-record.before-response",)

# The attach CI subset (#113): the family's lone member is its own CI representative.
_ATTACH_CI_SUBSET = ("attach.after-record.before-response",)

# The declare-commit CI subset (#143): the family's lone member is its own CI representative.
_DECLARE_COMMIT_CI_SUBSET = ("declare-commit.after-record.before-response",)

# The nudge CI subset (#113, #422): the family's lone member — the fired-fact-before-resume
# window the "one resume per exited generation" guarantee rests on — is its own CI representative.
_NUDGE_CI_SUBSET = ("nudge.after-fired-fact.before-resume",)

# The checks CI subset (#114): the family's recovery-critical member — the results-before-marker
# window — is its own CI representative.
_CHECKS_CI_SUBSET = ("checks.after-results.before-marker",)
_SHELL_CI_SUBSET = (
    "shell.after-mint-response.before-ack",
    "shell.after-ready.before-running",
    "shell.active-command",
    "shell.after-buffer.before-flush",
    "shell.after-apply.before-disposition",
    "shell.after-disposition.before-ack",
)

# The preempt CI subset (#370): the family's lone member is its own CI representative.
_PREEMPT_CI_SUBSET = ("preempt.after-kill.before-closure",)

# The close CI subset: the recovery-critical member — the drain's own
# after-close, before-record window — is its own CI representative.
_CLOSE_CI_SUBSET = ("close.after-close.before-record",)

# The usage-limit CI subset: the worker-side window is the family's
# recovery-critical member — the mark is durable, the park is not yet.
_USAGE_LIMIT_CI_SUBSET = ("usagelimit.worker-after-mark.before-park",)


# The trace CI subset: the family's lone member is its own CI representative.
_TRACE_CI_SUBSET = ("trace.after-export.before-cursor",)

# The lease trace CI subset: the family's lone member is its own CI representative.
_LEASE_TRACE_CI_SUBSET = ("leasetrace.after-export.before-cursor",)


# The host-lane CI subset: the family's lone member is its own CI representative.
_HOST_LANE_CI_SUBSET = ("hostlane.after-push.before-mark",)


# The egress CI subset: the later window; the full sweep runs both.
_EGRESS_CI_SUBSET = ("egress.after-commit.before-cursor",)

# The teardown CI subset: the mid-drain window, where a committed batch must be neither redone nor counted twice.
_TEARDOWN_CI_SUBSET = ("teardown.after-batch.before-next",)

# The act CI subset: the family's one window.
_ACT_CI_SUBSET = ("act.after-change.before-record",)

# The ingest CI subset: the later window, where the source has lost its token but still holds the runner's rows.
_INGEST_CI_SUBSET = ("ingest.after-config.before-removal",)

# The hosted-runner CI subset: the add's later window, where the runner is in the store and the host has not started it.
_HOSTRUNNER_CI_SUBSET = ("hostrunner.add.after-rows.before-start",)

# The release CI subset: the between-steps window; the full sweep runs the usage-limited one too.
_RELEASE_CI_SUBSET = (
    "release.after-hub.before-environments",
    "release.binding-intent.before-hub",
    "release.binding-after-release",
)
_TAKEOVER_CI_SUBSET = ("takeover.after-open.before-kill",)
_POLICY_CI_SUBSET = ("policy.after-advance.before-marker", "policy.after-open-change.before-marker")
_REBASE_CI_SUBSET = ("rebase.after-update.before-record",)
_BINDING_RECOVERY_CI_SUBSET = ("binding-recovery.after-hub-release",)

# The escalate CI subset: the later window, where the closure and its escalation are durable together.
_ESCALATE_CI_SUBSET = ("escalate.after-close.before-resume-clear",)

# The answer CI subset: the park resume and the woken pid durable together, the launch not yet disarmed.
_ANSWER_CI_SUBSET = ("answer.wake.after-record",)


def _select(points: list[str], ci_subset: tuple[str, ...]) -> list[str]:
    """The points to parametrize: all of ``points``, or its CI subset under the CI profile."""
    if os.environ.get("BLIZZARD_CRASH_SWEEP_CI") != "1":
        return points
    missing = [p for p in ci_subset if p not in points]
    # A subset point that no longer exists means the registry was renamed without updating the
    # CI selection — fail loudly rather than silently shrinking coverage (bzh:crash-point-registry).
    assert not missing, f"CI-subset crash points absent from the registry (renamed?): {missing}"
    chosen = set(ci_subset)
    return [p for p in points if p in chosen]


_POINTS = _select(_GENERIC_POINTS, _CI_SUBSET)
_RESUME_SWEEP = _select(_RESUME_POINTS, _RESUME_CI_SUBSET)
_ABANDON_SWEEP = _select(_ABANDON_POINTS, _ABANDON_CI_SUBSET)
_PAUSE_SWEEP = _select(_PAUSE_POINTS, _PAUSE_CI_SUBSET)
_FLOW_SWEEP = _select(_FLOW_POINTS, _FLOW_CI_SUBSET)
_ACTION_SWEEP = _select(_ACTION_POINTS, _ACTION_CI_SUBSET)
_MIGRATE_SWEEP = _select(_MIGRATE_POINTS, _MIGRATE_CI_SUBSET)
_ATTACH_SWEEP = _select(_ATTACH_POINTS, _ATTACH_CI_SUBSET)
_NUDGE_SWEEP = _select(_NUDGE_POINTS, _NUDGE_CI_SUBSET)
_CHECKS_SWEEP = _select(_CHECKS_POINTS, _CHECKS_CI_SUBSET)
_SHELL_SWEEP = _select(_SHELL_POINTS, _SHELL_CI_SUBSET)
_DECLARE_COMMIT_SWEEP = _select(_DECLARE_COMMIT_POINTS, _DECLARE_COMMIT_CI_SUBSET)
_PREEMPT_SWEEP = _select(_PREEMPT_POINTS, _PREEMPT_CI_SUBSET)
_CLOSE_SWEEP = _select(_CLOSE_POINTS, _CLOSE_CI_SUBSET)
_USAGE_LIMIT_SWEEP = _select(_USAGE_LIMIT_POINTS, _USAGE_LIMIT_CI_SUBSET)
_TRACE_SWEEP = _select(_TRACE_POINTS, _TRACE_CI_SUBSET)
_LEASE_TRACE_SWEEP = _select(_LEASE_TRACE_POINTS, _LEASE_TRACE_CI_SUBSET)
_HOST_LANE_SWEEP = _select(_HOST_LANE_POINTS, _HOST_LANE_CI_SUBSET)
_EGRESS_SWEEP = _select(_EGRESS_POINTS, _EGRESS_CI_SUBSET)
_TEARDOWN_SWEEP = _select(_TEARDOWN_POINTS, _TEARDOWN_CI_SUBSET)
_ACT_SWEEP = _select(_ACT_POINTS, _ACT_CI_SUBSET)
_INGEST_SWEEP = _select(_INGEST_POINTS, _INGEST_CI_SUBSET)
_HOSTRUNNER_SWEEP = _select(_HOSTRUNNER_POINTS, _HOSTRUNNER_CI_SUBSET)
_RELEASE_SWEEP = _select(_RELEASE_POINTS, _RELEASE_CI_SUBSET)
_POLICY_SWEEP = _select(_POLICY_POINTS, _POLICY_CI_SUBSET)
_REBASE_SWEEP = _select(_REBASE_POINTS, _REBASE_CI_SUBSET)
_ESCALATE_SWEEP = _select(_ESCALATE_POINTS, _ESCALATE_CI_SUBSET)
_ANSWER_SWEEP = _select(_ANSWER_POINTS, _ANSWER_CI_SUBSET)
_TAKEOVER_SWEEP = _select(_TAKEOVER_POINTS, _TAKEOVER_CI_SUBSET)
_BINDING_RECOVERY_SWEEP = _select(_BINDING_RECOVERY_POINTS, _BINDING_RECOVERY_CI_SUBSET)


def test_policy_sweep_covers_all_six_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BLIZZARD_CRASH_SWEEP_CI", raising=False)
    assert set(_select(_POLICY_POINTS, _POLICY_CI_SUBSET)) == {
        "policy.after-create-ref.before-merge-into",
        "policy.after-merge-into.before-advance",
        "policy.after-advance.before-marker",
        "policy.after-marker.before-delete-ref",
        "policy.after-open-change.before-marker",
        "policy.after-merged-read.before-marker",
    }


def test_rebase_sweep_covers_update_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BLIZZARD_CRASH_SWEEP_CI", raising=False)
    assert set(_select(_REBASE_POINTS, _REBASE_CI_SUBSET)) == {"rebase.after-update.before-record"}


def test_binding_recovery_registry_names() -> None:
    """Anchor the durable recovery boundaries independently of their implementation."""
    assert {point for point in _ALL_POINTS if point.startswith("binding-recovery.")} == {
        "binding-recovery.after-intent",
        "binding-recovery.after-hub-release",
        "binding-recovery.after-first-binding-release",
        "binding-recovery.after-binding-release",
    }


def test_ci_subset_covers_every_family(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every family prefix in the registry yields a non-empty CI-profile selection —
    a new registry point never silently drops out of CI coverage."""
    monkeypatch.setenv("BLIZZARD_CRASH_SWEEP_CI", "1")
    families = {p.split(".", 1)[0] for p in _ALL_POINTS}
    assert families, "the crash-point registry is empty — nothing to partition"
    ci_selected = (
        set(_select(_GENERIC_POINTS, _CI_SUBSET))
        | set(_select(_RESUME_POINTS, _RESUME_CI_SUBSET))
        | set(_select(_ABANDON_POINTS, _ABANDON_CI_SUBSET))
        | set(_select(_PAUSE_POINTS, _PAUSE_CI_SUBSET))
        | set(_select(_FLOW_POINTS, _FLOW_CI_SUBSET))
        | set(_select(_ACTION_POINTS, _ACTION_CI_SUBSET))
        | set(_select(_MIGRATE_POINTS, _MIGRATE_CI_SUBSET))
        | set(_select(_ATTACH_POINTS, _ATTACH_CI_SUBSET))
        | set(_select(_NUDGE_POINTS, _NUDGE_CI_SUBSET))
        | set(_select(_CHECKS_POINTS, _CHECKS_CI_SUBSET))
        | set(_select(_SHELL_POINTS, _SHELL_CI_SUBSET))
        | set(_select(_DECLARE_COMMIT_POINTS, _DECLARE_COMMIT_CI_SUBSET))
        | set(_select(_PREEMPT_POINTS, _PREEMPT_CI_SUBSET))
        | set(_select(_CLOSE_POINTS, _CLOSE_CI_SUBSET))
        | set(_select(_USAGE_LIMIT_POINTS, _USAGE_LIMIT_CI_SUBSET))
        | set(_select(_TRACE_POINTS, _TRACE_CI_SUBSET))
        | set(_select(_LEASE_TRACE_POINTS, _LEASE_TRACE_CI_SUBSET))
        | set(_select(_HOST_LANE_POINTS, _HOST_LANE_CI_SUBSET))
        | set(_select(_EGRESS_POINTS, _EGRESS_CI_SUBSET))
        | set(_select(_TEARDOWN_POINTS, _TEARDOWN_CI_SUBSET))
        | set(_select(_ACT_POINTS, _ACT_CI_SUBSET))
        | set(_select(_INGEST_POINTS, _INGEST_CI_SUBSET))
        | set(_select(_HOSTRUNNER_POINTS, _HOSTRUNNER_CI_SUBSET))
        | set(_select(_RELEASE_POINTS, _RELEASE_CI_SUBSET))
        | set(_select(_POLICY_POINTS, _POLICY_CI_SUBSET))
        | set(_select(_REBASE_POINTS, _REBASE_CI_SUBSET))
        | set(_select(_ESCALATE_POINTS, _ESCALATE_CI_SUBSET))
        | set(_select(_ANSWER_POINTS, _ANSWER_CI_SUBSET))
        | set(_select(_TAKEOVER_POINTS, _TAKEOVER_CI_SUBSET))
        | set(_select(_OPENCODE2_POINTS, _OPENCODE2_CI_SUBSET))
        | set(_select(_BINDING_RECOVERY_POINTS, _BINDING_RECOVERY_CI_SUBSET))
    )
    uncovered = {family for family in families if not any(p.startswith(f"{family}.") for p in ci_selected)}
    assert not uncovered, f"registry families with zero CI-subset coverage: {sorted(uncovered)}"


# --- The OpenCode-lineage windows — already-declared harness-neutral points a
# Claude-Code-shaped graph never reaches under an OpenCode lineage, not a new family. ---

# Derived by prefix filter against `_ALL_POINTS`, like every sibling family above, so a
# newly-registered point is never silently missing its OpenCode arm.
_OPENCODE_GENERIC_POINTS = [p for p in _ALL_POINTS if p.startswith(("spawn.", "advance."))]
_OPENCODE_RESUME_POINTS = [p for p in _ALL_POINTS if p.startswith("resume.")]

# Each mirrors its Claude-Code sibling's own CI representative (`_CI_SUBSET`/`_RESUME_CI_SUBSET`)
# — the same harness-neutral point, proven recoverable under an OpenCode lineage in CI too.
_OPENCODE_GENERIC_CI_SUBSET: tuple[str, ...] = ("spawn.after-lease-mint.before-spawn",)
_OPENCODE_RESUME_CI_SUBSET: tuple[str, ...] = ("resume.after-kill.before-reattach",)
_OPENCODE_GENERIC_SWEEP = _select(_OPENCODE_GENERIC_POINTS, _OPENCODE_GENERIC_CI_SUBSET)
_OPENCODE_RESUME_SWEEP = _select(_OPENCODE_RESUME_POINTS, _OPENCODE_RESUME_CI_SUBSET)


#: Hand-authored, not registry-filtered — `_RESUME_POINTS` shares `_OPENCODE_RESUME_POINTS`'s
#: exact predicate, so only an independent anchor catches either narrowing.
_RESUME_POINT_NAMES_BY_HAND = frozenset(
    {
        "resume.before-reattach",
        "resume.after-kill.before-reattach",
        "resume.after-reattach",
        "resume.wake.after-launch.before-record",
        "resume.wake.after-record",
        "resume.wake.after-boundary-record.before-launch",
    }
)


def test_opencode_named_points_are_swept_under_both_harnesses(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each window this phase closes under OpenCode is armed once per harness. The
    expected set is re-derived off the registry, never read back off the two tuples
    under test, so narrowing either fails loudly instead of passing by construction."""
    monkeypatch.delenv("BLIZZARD_CRASH_SWEEP_CI", raising=False)
    assert set(_RESUME_POINT_NAMES_BY_HAND) == set(_RESUME_POINTS), (
        "the hand-authored resume-point anchor has drifted from the registry — update "
        f"_RESUME_POINT_NAMES_BY_HAND: {sorted(set(_RESUME_POINT_NAMES_BY_HAND) ^ set(_RESUME_POINTS))}"
    )
    # Generic: off `_GENERIC_POINTS`, never `_OPENCODE_GENERIC_POINTS`'s own filter.
    # Resume: off the hand-authored literal above, never `_RESUME_POINTS`'s.
    should_cover_generic = [p for p in _GENERIC_POINTS if p.startswith(("spawn.", "advance."))]
    should_cover_resume = [p for p in _ALL_POINTS if p in _RESUME_POINT_NAMES_BY_HAND]
    should_cover = should_cover_generic + should_cover_resume
    assert should_cover_generic and should_cover_resume, (
        "the registry lost every spawn./advance. or every resume. point — nothing to sweep"
    )

    # The Claude Code leg: every point is in the unnarrowed registry lists the generic/
    # resume sweeps parametrize from, reached under Claude Code there.
    claude_generic = set(_select(_GENERIC_POINTS, _CI_SUBSET))
    claude_resume = set(_select(_RESUME_POINTS, _RESUME_CI_SUBSET))
    missing_claude = [p for p in should_cover if p not in claude_generic and p not in claude_resume]
    assert not missing_claude, f"OpenCode-lineage point(s) missing their Claude-Code leg: {missing_claude}"

    # The OpenCode leg: every point is in the tuples the OpenCode-lineage tests actually
    # parametrize from, recomputed fresh rather than read off the frozen module sweeps.
    opencode_generic = set(_select(_OPENCODE_GENERIC_POINTS, _OPENCODE_GENERIC_CI_SUBSET))
    opencode_resume = set(_select(_OPENCODE_RESUME_POINTS, _OPENCODE_RESUME_CI_SUBSET))
    missing_opencode = [p for p in should_cover if p not in opencode_generic and p not in opencode_resume]
    assert not missing_opencode, f"registry point(s) missing their own OpenCode sweep arm: {missing_opencode}"


def _assert_invariants(runner_dir: Path, hub_dir: Path, *, when: str, after_recovery: bool) -> None:
    """``when`` is prose only, for the assertion message — ``after_recovery`` is each call
    site's own explicit signal, never inferred from it. The raw, un-reconciled snapshot the
    instant a kill lands passes ``False``: ``ActiveLeaseProcessIsLive`` does not hold
    there by construction. A checkpoint reached only once REAP/RESUME reconciled it passes
    ``True``, so that check is asked for there."""
    violations = offline_violations(
        runner=load_runner_config(runner_dir), hub=load_hub_config(hub_dir), after_recovery=after_recovery
    )
    assert not violations, f"invariant violations {when}:\n" + "\n".join(str(v) for v in violations)


def _ingest_chunk(hub: httpx2.Client, forge: httpx2.Client, landed_file: str) -> str:
    """Pre-mint the sweep graph, file a fresh issue, and ingest it to a ready chunk."""
    minted = hub.post("/api/graphs", json={"definition_yaml": graph_yaml(landed_file)})
    assert minted.status_code == 201, minted.text
    issue = forge.post(f"/repos/{REPO}/issues", json={"title": landed_file, "body": "a crash-sweep chunk"})
    assert issue.status_code == 201, issue.text
    number = issue.json()["number"]
    ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{number}"]})
    assert ingested.status_code == 201, ingested.text
    chunk_id = ingested.json()["chunk_id"]
    # Ingest rests not-ready — promote so the sweep's scenarios claim it as before.
    assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    assert hub.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready"
    return chunk_id


def _assert_delivery_matches_declarations(
    crash_env: CrashEnv, runner_dir: Path, hub_dir: Path, hub: httpx2.Client, chunk_id: str, landed_file: str, base: str
) -> None:
    with _audit_connection(runner_dir) as conn:
        declarations = conn.execute(
            select(runner_schema.git_commit_declarations).where(
                runner_schema.git_commit_declarations.c.chunk_id == chunk_id
            )
        ).all()
    origin = crash_env.origins / "toy-api.git"
    tree = git_bare(origin, "log", "--oneline", "--", landed_file)
    commits = [line for line in tree.splitlines() if line.strip()]
    if declarations:
        assert len(commits) == 1, f"{landed_file} landed {len(commits)} times:\n{tree}"
        assert _merged_markers(hub, chunk_id) == [f"merged/{REPO}"]
        assert _landed_repos(hub_dir, chunk_id) == [REPO]
    else:
        assert not commits, tree
        assert _merged_markers(hub, chunk_id) == []
        assert _landed_repos(hub_dir, chunk_id) == []
        assert git_bare(origin, "rev-parse", "main") == base


# `claim.*` fires inside the HUB — the one `_GENERIC_POINTS` family that
# arms the hub rather than the runner; `test_kill9_at_crash_point` reads this to pick.
_HUB_SIDE_GENERIC_PREFIXES = ("claim.",)
_MINT_POINT = "spawn.after-lease-mint.before-spawn"


def _assert_mint_whole(runner_dir: Path, chunk_id: str) -> None:
    """On the killed store, the newest lease carries its owner, its token hash and its buffered ``lease.minted`` fact
    — the mint committed as one transaction, so a kill at its armed boundary finds every part of it."""
    with _audit_connection(runner_dir) as conn:
        lease = conn.execute(
            select(runner_schema.leases.c.lease_id, runner_schema.leases.c.harness_id)
            .where(runner_schema.leases.c.chunk_id == chunk_id)
            .order_by(runner_schema.leases.c.epoch.desc())
            .limit(1)
        ).one()
        token = conn.execute(
            select(runner_schema.lease_tokens.c.token_hash).where(runner_schema.lease_tokens.c.lease_id == lease[0])
        ).scalar_one_or_none()
        facts = conn.execute(
            select(runner_schema.outbound_buffer.c.seq)
            .where(runner_schema.outbound_buffer.c.lease_id == lease[0])
            .where(runner_schema.outbound_buffer.c.kind == "lease.minted")
        ).all()
    assert lease[1] is not None, "the newest lease was committed without its mint owner"
    assert token is not None, "the newest lease was committed without its token hash"
    assert len(facts) == 1, f"the newest lease buffered {len(facts)} lease.minted facts, not one"


@pytest.mark.parametrize("point", _POINTS)
def test_kill9_at_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` at ``point`` recovers to a correct state and the chunk lands once."""
    landed_file = f"LANDED-{point.replace('.', '_')}.md"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"
    on_hub = point.startswith(_HUB_SIDE_GENERIC_PREFIXES)
    base = git_bare(crash_env.origins / "toy-api.git", "rev-parse", "main")

    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=point if on_hub else None)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        # For a `claim.*` point, ingest+promote alone leaves the chunk ready; the runner's
        # own FILL claim below is what drives the hub into the armed window.
        chunk_id = _ingest_chunk(hub, crash_env.forge, landed_file)

        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=None if on_hub else point)

        # Wait for whichever ARMED daemon reaches its point and self-SIGKILLs.
        code = wait_death(hub_proc if on_hub else runner_proc)
        assert code == -9, f"armed daemon at {point} exited {code}, not SIGKILL (-9); point never reached?"

        # Invariant checker green right after the crash — the durable facts are consistent.
        _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)
        if point == _MINT_POINT:
            _assert_mint_whole(runner_dir, chunk_id)
        if point == "advance.after-buffer.before-flush":
            with _audit_connection(runner_dir) as conn:
                payload = conn.execute(
                    select(runner_schema.outbound_buffer.c.payload)
                    .where(runner_schema.outbound_buffer.c.chunk_id == chunk_id)
                    .where(runner_schema.outbound_buffer.c.kind == COMPLETION_KIND)
                ).scalar_one()
            assert json.loads(payload)["submission"]["reason"] == (
                "the mock harness committed the change; checks are green"
            )

        # Restart the killed daemon unarmed (startup = REAP first, for the runner) and
        # let it converge.
        if on_hub:
            hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
            await_http(hub, "/api/health", proc=hub_proc)
        else:
            runner_proc = start_runner(runner_dir, crash_point=None)

        status = wait_status(hub, chunk_id, {"done", "stopped", "needs_human"})
        assert status == "done", f"chunk did not converge to done after kill at {point} (last {status!r})"

        _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)
        if point == "advance.after-buffer.before-flush":
            detail = hub.get(f"/api/chunks/{chunk_id}").json()
            build = [transition for transition in detail["history"] if transition["from_node_name"] == "build"]
            assert len(build) == 1
            assert build[0]["reason"] == "the mock harness committed the change; checks are green"

        # Exactly-once delivery: the file is reachable from bare main exactly once.
        tree = git_bare(crash_env.origins / "toy-api.git", "log", "--oneline", "--", landed_file)
        commits = [line for line in tree.splitlines() if line.strip()]
        if point.startswith("spawn."):
            _assert_delivery_matches_declarations(crash_env, runner_dir, hub_dir, hub, chunk_id, landed_file, base)
        else:
            assert len(commits) == 1, f"{landed_file} landed {len(commits)} times on bare main:\n{tree}"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


def _ingest_migrate_chunk(hub: httpx2.Client, forge: httpx2.Client, landed_file: str) -> tuple[str, str]:
    """Mint the migrate target + source graphs, file a fresh issue, ingest + promote a
    chunk pinned to the source. Returns (chunk_id, target_graph_id)."""
    target = hub.post("/api/graphs", json={"definition_yaml": migrate_target_yaml(landed_file)})
    assert target.status_code == 201, target.text
    src = hub.post("/api/graphs", json={"definition_yaml": migrate_source_yaml()})
    assert src.status_code == 201, src.text
    issue = forge.post(f"/repos/{REPO}/issues", json={"title": landed_file, "body": "a migrate crash-sweep chunk"})
    assert issue.status_code == 201, issue.text
    number = issue.json()["number"]
    ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{number}"]})
    assert ingested.status_code == 201, ingested.text
    chunk_id = ingested.json()["chunk_id"]
    assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    assert hub.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready"
    return chunk_id, target.json()["graph_id"]


@pytest.mark.parametrize("point", _MIGRATE_SWEEP)
def test_kill9_at_migrate_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` right after a cross-graph migration is recorded still recovers (#90) —
    the migration fact survives the crash and the chunk lands on bare ``main`` exactly
    once, its history carrying exactly one migration."""
    landed_file = f"LANDED-{point.replace('.', '_')}.md"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"

    # Arm the HUB: the migrate window opens inside its completions handler, not the runner.
    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=point)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        chunk_id, target_graph_id = _ingest_migrate_chunk(hub, crash_env.forge, landed_file)

        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=None)

        # The runner claims, the worker migrates, and the hub self-SIGKILLs in the window.
        code = wait_death(hub_proc)
        assert code == -9, f"armed hub at {point} exited {code}, not SIGKILL (-9); point never reached?"
        _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)

        # The migration is durable even though the MIGRATED response never returned.
        hub_engine = create_engine_from_url(load_hub_config(hub_dir).db_url)
        with hub_engine.connect() as conn:
            migrations = conn.execute(
                hub_scoped(
                    select(hub_schema.chunk_migrations).where(hub_schema.chunk_migrations.c.chunk_id == chunk_id)
                )
            ).all()
        assert len(migrations) == 1, "the migration fact was not durably recorded before the crash"

        # Restart the hub UNARMED; the runner's replayed completion re-derives MIGRATED and
        # the chunk re-queues + lands under the target graph.
        hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
        await_http(hub, "/api/health", proc=hub_proc)

        status = wait_status(hub, chunk_id, {"done", "stopped", "needs_human"})
        assert status == "done", f"chunk did not converge to done after kill at {point} (last {status!r})"
        _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)

        detail = hub.get(f"/api/chunks/{chunk_id}").json()
        assert detail["graph_id"] == target_graph_id, "the chunk was not re-pinned to the target graph"
        assert len(detail["migrations"]) == 1, "the two-graph history is missing its migration step"

        # Exactly-once: the target graph's build is the only branch that lands the file.
        tree = git_bare(crash_env.origins / "toy-api.git", "log", "--oneline", "--", landed_file)
        commits = [line for line in tree.splitlines() if line.strip()]
        assert len(commits) == 1, f"{landed_file} landed {len(commits)} times on bare main:\n{tree}"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


def _ingest_intended_migrate_chunk(hub: httpx2.Client, forge: httpx2.Client, landed_file: str) -> tuple[str, str]:
    """Mint the (plain, single-graph) source and its migration target, file a fresh
    issue, ingest + promote a chunk pinned to the source, then PATCH a ``forced``
    migration intent onto it — the intent's window is open at ``ready`` (before any
    claim), so this stands the intent up before the runner ever touches the chunk.
    Returns ``(chunk_id, target_graph_id)``."""
    target = hub.post("/api/graphs", json={"definition_yaml": migrate_target_yaml(landed_file)})
    assert target.status_code == 201, target.text
    target_graph_id = target.json()["graph_id"]
    src = hub.post("/api/graphs", json={"definition_yaml": intended_migrate_source_yaml()})
    assert src.status_code == 201, src.text
    issue = forge.post(
        f"/repos/{REPO}/issues", json={"title": landed_file, "body": "an intended-migration crash-sweep chunk"}
    )
    assert issue.status_code == 201, issue.text
    number = issue.json()["number"]
    ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{number}"]})
    assert ingested.status_code == 201, ingested.text
    chunk_id = ingested.json()["chunk_id"]
    assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    assert hub.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready"
    patched = hub.patch(
        f"/api/chunks/{chunk_id}", json={"intended_migration": {"to_graph": target_graph_id, "node": "build"}}
    )
    assert patched.status_code == 202, patched.text
    return chunk_id, target_graph_id


@pytest.mark.parametrize("point", _MIGRATE_SWEEP)
def test_kill9_at_migrate_crash_point_for_an_intended_migration(
    crash_env: CrashEnv, tmp_path: Path, point: str
) -> None:
    """A ``kill -9`` right after an **intended** migration is recorded still recovers —
    the intent is durably cleared in the same transaction as the migration
    fact, so recovery never re-fires it, and the target's build + deliver lands once."""
    landed_file = f"LANDED-INTENDED-{point.replace('.', '_')}.md"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"

    # Arm the HUB: the migrate window opens inside its completions handler, not the runner.
    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=point)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        chunk_id, target_graph_id = _ingest_intended_migrate_chunk(hub, crash_env.forge, landed_file)

        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=None)

        # The runner claims, the worker completes `build`, the consult fires the standing
        # intent, and the hub self-SIGKILLs in the window.
        code = wait_death(hub_proc)
        assert code == -9, f"armed hub at {point} exited {code}, not SIGKILL (-9); point never reached?"
        _assert_invariants(
            runner_dir, hub_dir, when=f"immediately after intended-migration kill at {point}", after_recovery=False
        )

        # The intent must be cleared in the SAME transaction as the migration fact — a
        # crash that recorded one but not the other would re-fire the migration on recovery.
        hub_engine = create_engine_from_url(load_hub_config(hub_dir).db_url)
        with hub_engine.connect() as conn:
            migrations = conn.execute(
                hub_scoped(
                    select(hub_schema.chunk_migrations).where(hub_schema.chunk_migrations.c.chunk_id == chunk_id)
                )
            ).all()
            intent = conn.execute(
                hub_scoped(
                    select(hub_schema.chunks.c.intended_migration).where(hub_schema.chunks.c.chunk_id == chunk_id)
                )
            ).scalar_one()
        assert len(migrations) == 1, "the migration fact was not durably recorded before the crash"
        assert intent is None, "the intent was not durably cleared alongside the migration fact"

        # Restart the hub UNARMED; the runner's replayed completion re-derives MIGRATED and
        # the chunk re-queues + lands under the target graph — the intent never re-fires.
        hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
        await_http(hub, "/api/health", proc=hub_proc)

        status = wait_status(hub, chunk_id, {"done", "stopped", "needs_human"})
        assert status == "done", f"chunk did not converge to done after kill at {point} (last {status!r})"
        _assert_invariants(
            runner_dir, hub_dir, when=f"after intended-migration convergence past {point}", after_recovery=True
        )

        detail = hub.get(f"/api/chunks/{chunk_id}").json()
        assert detail["graph_id"] == target_graph_id, "the chunk was not re-pinned to the intent's target graph"
        assert len(detail["migrations"]) == 1, "the two-graph history is missing its migration step — or has two"
        assert detail["intended_migration"] is None, "the intent re-appeared on recovery — it must land only once"

        # Exactly-once: the target graph's build is the only branch that lands the file.
        tree = git_bare(crash_env.origins / "toy-api.git", "log", "--oneline", "--", landed_file)
        commits = [line for line in tree.splitlines() if line.strip()]
        assert len(commits) == 1, f"{landed_file} landed {len(commits)} times on bare main:\n{tree}"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


def _ingest_migrate_hub_chunk(hub: httpx2.Client, forge: httpx2.Client, title: str) -> tuple[str, str]:
    """Mint the hub-landing migrate target + source graphs, file a fresh
    issue, ingest + promote a chunk pinned to the source. Returns (chunk_id, target_graph_id)."""
    target = hub.post("/api/graphs", json={"definition_yaml": migrate_hub_target_yaml()})
    assert target.status_code == 201, target.text
    src = hub.post("/api/graphs", json={"definition_yaml": migrate_hub_source_yaml()})
    assert src.status_code == 201, src.text
    issue = forge.post(f"/repos/{REPO}/issues", json={"title": title, "body": "a hub-landing migrate crash chunk"})
    assert issue.status_code == 201, issue.text
    number = issue.json()["number"]
    ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{number}"]})
    assert ingested.status_code == 201, ingested.text
    chunk_id = ingested.json()["chunk_id"]
    assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    assert hub.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready"
    return chunk_id, target.json()["graph_id"]


@pytest.mark.parametrize("point", _MIGRATE_SWEEP)
def test_kill9_at_migrate_crash_point_landing_on_a_hub_node(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` at the migrate window when the migration lands on a **hub** node
    still recovers — the retained route and derived ``delivering`` state
    let the holding runner's ADVANCE poll carry the chunk to ``done`` without wedging."""
    title = f"HUB-MIGRATE-{point.replace('.', '_')}"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"

    # Arm the HUB: the migrate window opens inside its completions handler, not the runner.
    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=point)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        chunk_id, target_graph_id = _ingest_migrate_hub_chunk(hub, crash_env.forge, title)

        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=None)

        # The runner claims, the worker migrates onto the hub node, and the hub self-SIGKILLs.
        code = wait_death(hub_proc)
        assert code == -9, f"armed hub at {point} exited {code}, not SIGKILL (-9); point never reached?"
        _assert_invariants(
            runner_dir, hub_dir, when=f"immediately after hub-landing kill at {point}", after_recovery=False
        )

        # The migration is durable even though the response never returned — and it landed on
        # the hub-executed node, so the chunk derives `delivering`, never `ready`.
        hub_engine = create_engine_from_url(load_hub_config(hub_dir).db_url)
        with hub_engine.connect() as conn:
            migrations = conn.execute(
                hub_scoped(
                    select(hub_schema.chunk_migrations).where(hub_schema.chunk_migrations.c.chunk_id == chunk_id)
                )
            ).all()
        assert len(migrations) == 1, "the migration fact was not durably recorded before the crash"

        # Restart the hub UNARMED; the retained route means the holding runner's ADVANCE poll
        # drives the landed hub node to `done` — no fresh claim, no re-queue.
        hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
        await_http(hub, "/api/health", proc=hub_proc)

        status = wait_status(hub, chunk_id, {"done", "stopped", "needs_human"})
        assert status == "done", (
            f"hub-landing migration did not converge to done after kill at {point} (last {status!r}) — "
            "a `delivering` timeout here means the retained-route chunk wedged with nothing driving it"
        )
        _assert_invariants(runner_dir, hub_dir, when=f"after hub-landing convergence past {point}", after_recovery=True)

        detail = hub.get(f"/api/chunks/{chunk_id}").json()
        assert detail["graph_id"] == target_graph_id, "the chunk was not re-pinned to the target graph"
        assert len(detail["migrations"]) == 1, "the two-graph history is missing its migration step"
        assert detail["migrations"][0]["to_graph_name"] == "triage-hub"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


# The seeded lease's known plaintext token, and the artifact the worker attaches.
_ATTACH_TOKEN = "the-attach-lease-token"
_ATTACH_NAME = "review-findings"
_ATTACH_CONTENT = "the worker's explicit per-produces artifact\n"
_ATTACH_NOW = datetime(2026, 7, 19, 12, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize("point", _ATTACH_SWEEP)
def test_kill9_at_attach_crash_point(crash_env: CrashEnv, tmp_path: Path, refused_url: str, point: str) -> None:
    """A ``kill -9`` right after the runner records a worker attachment keeps it, with
    full provenance readable against the same store after the ungraceful death."""
    runner_dir = tmp_path / "runner"
    # Nothing listens on ``refused_url`` — the attach path never calls the hub; the loop's hub
    # polls just fail and are swallowed, and the local API serves regardless.
    write_runner_config(
        runner_dir,
        workspace=crash_env.workspace,
        bin_dir=crash_env.bin_dir,
        hub_url=refused_url,
        join=False,
    )
    db_url = load_runner_config(runner_dir).db_url

    # Seed a lease + its capability token, then park it, through a store the daemon does not
    # yet hold; dispose so the hosted daemon opens the sqlite file with no concurrent writer.
    engine = create_engine_from_url(db_url)
    store = registered_fixture_store(engine)
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_attach",
                chunk_id="ch_attach",
                graph_id="gr_attach",
                node_id="nd_review",
                node_name="review",
                epoch=4,
                retries_max=2,
                created_at=_ATTACH_NOW,
            )
        )
    )
    store.record_lease_token("lease_attach", TokenHash(_ATTACH_TOKEN).hex, _ATTACH_NOW)
    record_ask_in_unit(
        store,
        lease_id="lease_attach",
        chunk_id="ch_attach",
        question_id="q_park",
        question="parked so REAP leaves the seeded lease be",
        options=[],
        session=None,
        asked_at=_ATTACH_NOW,
    )
    store.record_park(lease_id="lease_attach", chunk_id="ch_attach", question_id="q_park", parked_at=_ATTACH_NOW)
    engine.dispose()

    runner_proc = start_runner(runner_dir, crash_point=point)
    runner = None
    try:
        runner = runner_api(runner_dir, await_host(runner_dir, runner_proc))

        # The runner records the attachment durably, then self-SIGKILLs before the response —
        # the client sees the killed connection, never a 200.
        with pytest.raises(httpx2.HTTPError):
            runner.post(
                "/api/leases/lease_attach/attachments",
                json={"name": _ATTACH_NAME, "content": _ATTACH_CONTENT},
                headers={"X-Winter-Lease-Token": _ATTACH_TOKEN},
            )
        code = wait_death(runner_proc)
        assert code == -9, f"armed runner at {point} exited {code}, not SIGKILL (-9); point never reached?"

        # Durable across the kill -9: reopen the same store — the attachment is what the
        # worker submitted, though the 200 never returned.
        engine2 = create_engine_from_url(db_url)
        try:
            assert SqlAlchemyRunnerStore(engine2, runner_store_errors()).attachments_for_lease("lease_attach") == {
                _ATTACH_NAME: _ATTACH_CONTENT
            }
            with engine2.connect() as conn:
                rows = conn.execute(
                    select(runner_schema.attachments).where(
                        runner_schema.attachments.c.runner_id == FIXTURE_RUNNER_ID,
                        runner_schema.attachments.c.lease_id == "lease_attach",
                    )
                ).all()
            assert len(rows) == 1, "the attachment was not durably recorded before the crash"
            row = rows[0]._mapping  # pyright: ignore[reportPrivateUsage]  # Row._mapping is SQLAlchemy's documented public mapping view
            assert (row["chunk_id"], row["node_id"], row["epoch"], row["name"]) == (
                "ch_attach",
                "nd_review",
                4,
                _ATTACH_NAME,
            ), "the attachment's provenance did not survive intact"
        finally:
            engine2.dispose()

        # The invariant checker is green over the durable runner facts right after the crash.
        violations = offline_violations(runner=load_runner_config(runner_dir))
        assert not violations, "invariant violations after the attach crash:\n" + "\n".join(str(v) for v in violations)

        # Restart the runner UNARMED; the attachment is still readable against the same store.
        runner_proc = start_runner(runner_dir, crash_point=None)
        await_host(runner_dir, runner_proc)
        engine3 = create_engine_from_url(db_url)
        try:
            assert SqlAlchemyRunnerStore(engine3, runner_store_errors()).attachments_for_lease("lease_attach") == {
                _ATTACH_NAME: _ATTACH_CONTENT
            }
        finally:
            engine3.dispose()
    finally:
        if runner is not None:
            runner.close()
        terminate(runner_proc)


_DECLARE_COMMIT_TOKEN = "the-declare-commit-lease-token"
# The env the basic provider allocates for the seeded chunk (named by the chunk id) and its repo — the
# declare edge checks the repo against that env's real manifest, so these must be the actual ones.
_DECLARE_COMMIT_ENV = "ch_declare_commit"
_DECLARE_COMMIT_REPO = REPO_NAME
_DECLARE_COMMIT_BRANCH = "feat/declare-commit"
_DECLARE_COMMIT_SHA = "deadbeefcafef00d"
_DECLARE_COMMIT_NOW = datetime(2026, 7, 22, 12, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize("point", _DECLARE_COMMIT_SWEEP)
def test_kill9_at_declare_commit_crash_point(crash_env: CrashEnv, tmp_path: Path, refused_url: str, point: str) -> None:
    """A ``kill -9`` right after the runner records a worker git-commit declaration keeps
    it, with full provenance readable against the same store after the ungraceful death."""
    runner_dir = tmp_path / "runner"
    # Materialize the env's worktrees directly (this scenario seeds its lease + binding,
    # skipping FILL's acquire), through the same basic provider the daemon uses.
    [acquired] = BasicWorkspaceProvider(
        str(crash_env.workspace), repos=world_repos(crash_env.workspace), max_environments=1, git=env_git()
    ).acquire("ch_declare_commit", 1, [])
    # Nothing listens on ``refused_url`` — the declare path never calls the hub; the loop's
    # hub polls just fail and are swallowed, and the local API serves regardless.
    write_runner_config(
        runner_dir,
        workspace=crash_env.workspace,
        bin_dir=crash_env.bin_dir,
        hub_url=refused_url,
        join=False,
    )
    db_url = load_runner_config(runner_dir).db_url

    # Seed a lease + its capability token, then park it, through a store the daemon does not
    # yet hold; dispose so the hosted daemon opens the sqlite file with no concurrent writer.
    engine = create_engine_from_url(db_url)
    store = registered_fixture_store(engine)
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_declare_commit",
                chunk_id="ch_declare_commit",
                graph_id="gr_declare_commit",
                node_id="nd_build",
                node_name="build",
                epoch=4,
                retries_max=2,
                created_at=_DECLARE_COMMIT_NOW,
            )
        )
    )
    store.record_lease_token("lease_declare_commit", TokenHash(_DECLARE_COMMIT_TOKEN).hex, _DECLARE_COMMIT_NOW)
    # The env this declaration resolves against — the declare edge reads the chunk's
    # bindings to decide which environment's manifest to check the repo against.
    store.record_binding(
        chunk_id="ch_declare_commit",
        environment_id=_DECLARE_COMMIT_ENV,
        workdir=acquired.workdir,
        bound_at=_DECLARE_COMMIT_NOW,
        workspace_id=TEST_WORKSPACE_ID,
    )
    record_ask_in_unit(
        store,
        lease_id="lease_declare_commit",
        chunk_id="ch_declare_commit",
        question_id="q_park",
        question="parked so REAP leaves the seeded lease be",
        options=[],
        session=None,
        asked_at=_DECLARE_COMMIT_NOW,
    )
    store.record_park(
        lease_id="lease_declare_commit",
        chunk_id="ch_declare_commit",
        question_id="q_park",
        parked_at=_DECLARE_COMMIT_NOW,
    )
    engine.dispose()

    runner_proc = start_runner(runner_dir, crash_point=point)
    runner = None
    try:
        runner = runner_api(runner_dir, await_host(runner_dir, runner_proc))

        # The runner records the declaration durably, then self-SIGKILLs before the
        # response — the client sees the killed connection, never a 200.
        with pytest.raises(httpx2.HTTPError):
            runner.post(
                "/api/leases/lease_declare_commit/git-commits",
                json={
                    "repo": _DECLARE_COMMIT_REPO,
                    "branch": _DECLARE_COMMIT_BRANCH,
                    "commit": _DECLARE_COMMIT_SHA,
                },
                headers={"X-Winter-Lease-Token": _DECLARE_COMMIT_TOKEN},
            )
        code = wait_death(runner_proc)
        assert code == -9, f"armed runner at {point} exited {code}, not SIGKILL (-9); point never reached?"

        # Durable across the kill -9: reopen the same store — the declaration is what
        # the worker submitted, though the 200 never returned.
        engine2 = create_engine_from_url(db_url)
        try:
            declarations = SqlAlchemyRunnerStore(engine2, runner_store_errors()).git_commit_declarations_for_lease(
                "lease_declare_commit"
            )
            assert set(declarations) == {(_DECLARE_COMMIT_ENV, _DECLARE_COMMIT_REPO)}
            declared = declarations[(_DECLARE_COMMIT_ENV, _DECLARE_COMMIT_REPO)]
            assert (declared.environment_id, declared.repo, declared.branch, declared.commit) == (
                _DECLARE_COMMIT_ENV,
                _DECLARE_COMMIT_REPO,
                _DECLARE_COMMIT_BRANCH,
                _DECLARE_COMMIT_SHA,
            )
            with engine2.connect() as conn:
                rows = conn.execute(
                    select(runner_schema.git_commit_declarations).where(
                        runner_schema.git_commit_declarations.c.runner_id == FIXTURE_RUNNER_ID,
                        runner_schema.git_commit_declarations.c.lease_id == "lease_declare_commit",
                    )
                ).all()
            assert len(rows) == 1, "the declaration was not durably recorded before the crash"
            row = rows[0]._mapping  # pyright: ignore[reportPrivateUsage]  # Row._mapping is SQLAlchemy's documented public mapping view
            assert (row["chunk_id"], row["node_id"], row["epoch"]) == ("ch_declare_commit", "nd_build", 4), (
                "the declaration's provenance did not survive intact"
            )
        finally:
            engine2.dispose()

        # The invariant checker is green over the durable runner facts right after the crash.
        violations = offline_violations(runner=load_runner_config(runner_dir))
        assert not violations, "invariant violations after the declare-commit crash:\n" + "\n".join(
            str(v) for v in violations
        )

        # Restart the runner UNARMED; the declaration is still readable against the same store.
        runner_proc = start_runner(runner_dir, crash_point=None)
        await_host(runner_dir, runner_proc)
        engine3 = create_engine_from_url(db_url)
        try:
            declarations = SqlAlchemyRunnerStore(engine3, runner_store_errors()).git_commit_declarations_for_lease(
                "lease_declare_commit"
            )
            assert set(declarations) == {(_DECLARE_COMMIT_ENV, _DECLARE_COMMIT_REPO)}
        finally:
            engine3.dispose()
    finally:
        if runner is not None:
            runner.close()
        terminate(runner_proc)


def _ingest_nudge_chunk(hub: httpx2.Client, forge: httpx2.Client, landed_file: str) -> str:
    """:func:`_ingest_chunk`'s twin, minting :func:`nudge_graph_yaml` instead of
    :func:`graph_yaml` — the one unattached ``produces:`` name is what opens the
    `nudge.*` windows this scenario arms."""
    minted = hub.post("/api/graphs", json={"definition_yaml": nudge_graph_yaml(landed_file)})
    assert minted.status_code == 201, minted.text
    issue = forge.post(f"/repos/{REPO}/issues", json={"title": landed_file, "body": "a nudge crash-sweep chunk"})
    assert issue.status_code == 201, issue.text
    number = issue.json()["number"]
    ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{number}"]})
    assert ingested.status_code == 201, ingested.text
    chunk_id = ingested.json()["chunk_id"]
    assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    assert hub.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready"
    return chunk_id


@pytest.mark.parametrize("point", _NUDGE_SWEEP)
def test_kill9_at_nudge_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` at a `nudge.*` window recovers with the exit's nudge spent at most once
    and the chunk still landing exactly once."""
    landed_file = f"NUDGE-LANDED-{point.replace('.', '_')}.md"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"

    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        chunk_id = _ingest_nudge_chunk(hub, crash_env.forge, landed_file)

        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=point)

        code = wait_death(runner_proc)
        assert code == -9, f"armed runner at {point} exited {code}, not SIGKILL (-9); point never reached?"

        _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)

        runner_proc = start_runner(runner_dir, crash_point=None)

        status = wait_status(hub, chunk_id, {"done", "stopped", "needs_human"})
        assert status == "done", f"chunk did not converge to done after kill at {point} (last {status!r})"

        _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)

        # Exactly-once delivery, as every scenario asserts.
        tree = git_bare(crash_env.origins / "toy-api.git", "log", "--oneline", "--", landed_file)
        commits = [line for line in tree.splitlines() if line.strip()]
        assert len(commits) == 1, f"{landed_file} landed {len(commits)} times on bare main:\n{tree}"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


@pytest.mark.parametrize("point", _SHELL_SWEEP)
def test_shell_recovery(tmp_path: Path, point: str) -> None:
    """Recover a shell lease across process loss, using the same durable runner store."""
    cmd = [sys.executable, "-m", "tests.crash.shell_runner", str(tmp_path), point]
    env = {**os.environ, ENV_CRASH_POINT: point, ENV_CRASH_FENCE: "1"}
    first = subprocess.run(cmd, env=env, timeout=40, check=False)
    assert first.returncode == -signal.SIGKILL, point
    env.pop(ENV_CRASH_POINT)
    subprocess.run(cmd, env=env, timeout=40, check=True)
    assert not (tmp_path / "overlap").exists()
    launches = (tmp_path / "launches").read_text().splitlines()
    assert len(launches) == len(set(launches))
    accepted = list(tmp_path.glob("accepted-*"))
    assert len(accepted) == 1
    completion = json.loads(accepted[0].read_text())
    assert completion["choice"] == "pass"
    submissions = [json.loads(line) for line in (tmp_path / "submits").read_text().splitlines()]
    assert submissions and all(submission == completion for submission in submissions)
    if point == "shell.after-apply.before-disposition":
        assert len(submissions) == 2
    report = json.loads(completion["artifacts"][0]["content"])
    assert [result["slug"] for result in report["results"]] == ["first", "last"]
    epoch = completion["epoch"]
    plans = [json.loads(line) for line in (tmp_path / "plans").read_text().splitlines()]
    if point == "shell.after-ready.before-running":
        assert epoch == 1 and plans == [[epoch, completion["lease_id"]]] * 2
        assert launches == ["1:first", "1:last"]
    else:
        assert len({lease for _, lease in plans}) == len(plans)
    assert plans[-1] == [epoch, completion["lease_id"]]
    assert launches[-2:] == [f"{epoch}:first", f"{epoch}:last"]
    if point == "shell.after-mint-response.before-ack":
        denied = int((tmp_path / "denied").read_text())
        pushes = [json.loads(line) for line in (tmp_path / "pushes").read_text().splitlines()]
        assert pushes[:2] == [[denied], [denied]]
        assert epoch > 1
        assert len(plans) == 1
    if point in {"shell.after-running.before-release", "shell.active-command", "shell.after-capture.before-buffer"}:
        assert epoch > 1
        assert len(plans) == 2
    if point in {
        "shell.after-buffer.before-flush",
        "shell.after-apply.before-disposition",
        "shell.after-disposition.before-ack",
    }:
        assert epoch == 1
        assert len(launches) == 2


def _ingest_checks_chunk(hub: httpx2.Client, forge: httpx2.Client, landed_file: str) -> str:
    """:func:`_ingest_chunk`'s twin, minting :func:`checks_graph_yaml` — the one green
    ``checks:`` command on ``build`` is what opens the `checks.*` windows this scenario arms."""
    minted = hub.post("/api/graphs", json={"definition_yaml": checks_graph_yaml(landed_file)})
    assert minted.status_code == 201, minted.text
    issue = forge.post(f"/repos/{REPO}/issues", json={"title": landed_file, "body": "a checks crash-sweep chunk"})
    assert issue.status_code == 201, issue.text
    number = issue.json()["number"]
    ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{number}"]})
    assert ingested.status_code == 201, ingested.text
    chunk_id = ingested.json()["chunk_id"]
    assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    assert hub.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready"
    return chunk_id


@pytest.mark.parametrize("point", _CHECKS_SWEEP)
def test_kill9_at_checks_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` at a `checks.*` window recovers with the chunk still landing exactly
    once and ``runner:checks-recorded-when-marked`` green."""
    landed_file = f"CHECKS-LANDED-{point.replace('.', '_')}.md"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"

    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        chunk_id = _ingest_checks_chunk(hub, crash_env.forge, landed_file)

        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=point)

        code = wait_death(runner_proc)
        assert code == -9, f"armed runner at {point} exited {code}, not SIGKILL (-9); point never reached?"

        _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)

        runner_proc = start_runner(runner_dir, crash_point=None)

        status = wait_status(hub, chunk_id, {"done", "stopped", "needs_human"})
        assert status == "done", f"chunk did not converge to done after kill at {point} (last {status!r})"

        _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)

        tree = git_bare(crash_env.origins / "toy-api.git", "log", "--oneline", "--", landed_file)
        commits = [line for line in tree.splitlines() if line.strip()]
        assert len(commits) == 1, f"{landed_file} landed {len(commits)} times on bare main:\n{tree}"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


def _pre_declare_graph_yaml(landed_file: str, pushed_marker: Path, go_marker: Path) -> str:
    """:func:`graph_yaml`'s ``build -> deliver`` shape, with
    :func:`tests.crash.support.pre_declare_build_script` in place of :func:`build_script` — the
    pre-declaration-window scenario's build node (``bzh:crash-sweep`` case 2)."""
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": pre_declare_build_script(landed_file, pushed_marker, go_marker),
                "produces": [{"name": "commit", "kind": "git_commit"}],
                "judgement": {
                    "prompt": "verdict('pass', 'the mock harness committed the change; checks are green')\n",
                    "choices": {
                        "pass": {
                            "description": "The change is committed and the node's checks are green.",
                            "to": "deliver",
                        }
                    },
                },
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "deliver": land_node(),
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


def _ingest_pre_declare_chunk(
    hub: httpx2.Client, forge: httpx2.Client, landed_file: str, pushed_marker: Path, go_marker: Path
) -> str:
    """Mint the pre-declaration-window graph and ingest a fresh issue against it to a ready chunk."""
    minted = hub.post(
        "/api/graphs", json={"definition_yaml": _pre_declare_graph_yaml(landed_file, pushed_marker, go_marker)}
    )
    assert minted.status_code == 201, minted.text
    issue = forge.post(f"/repos/{REPO}/issues", json={"title": landed_file, "body": "a pre-declaration-window chunk"})
    assert issue.status_code == 201, issue.text
    number = issue.json()["number"]
    ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{number}"]})
    assert ingested.status_code == 201, ingested.text
    chunk_id = ingested.json()["chunk_id"]
    assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    assert hub.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready"
    return chunk_id


def test_kill9_runner_daemon_after_session_end(crash_env: CrashEnv, tmp_path: Path) -> None:
    """External ``kill -9`` of the runner daemon strictly AFTER the worker's commit is
    declared and its ``SessionEnd`` is durable — the exit-is-done recovery path
    (``_crash_orphaned``'s ``ended`` skip), pinned deterministically (``bzh:crash-sweep``)."""
    landed_file = "LANDED-runner-after-session-end.md"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"

    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        chunk_id = _ingest_chunk(hub, crash_env.forge, landed_file)
        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=None)

        assert wait_status(hub, chunk_id, {"running"}) == "running"
        lease_id, epoch, session_id, worker_pid = _lease_for_chunk(runner_dir, chunk_id)

        # Fence: wait for the durable SessionEnd fact — the runner stays alive throughout,
        # so both the declare and the session-end POST land before the kill.
        _wait_session_ended(runner_dir, lease_id)
        # Property 2: the window is provably open at the kill instant, not merely hoped for.
        assert _git_commit_declared(runner_dir, lease_id), "session ended before its commit was declared"
        pre_kill_status = hub.get(f"/api/chunks/{chunk_id}").json()["status"]
        assert pre_kill_status != "done", "the original daemon already judged the chunk before the kill landed"

        pid_before = runner_proc.pid
        runner_proc.kill()
        runner_proc.wait(timeout=10)

        _assert_invariants(
            runner_dir, hub_dir, when="after external kill -9 following the worker's session-end", after_recovery=True
        )

        runner_proc = start_runner(runner_dir, crash_point=None)
        assert runner_proc.pid != pid_before
        assert wait_status(hub, chunk_id, {"done"}) == "done", "chunk did not converge after runner kill -9"
        _assert_invariants(runner_dir, hub_dir, when="after runner-daemon recovery", after_recovery=True)

        after = leases_for_chunk(runner_dir, chunk_id)
        assert len(after) == 1, f"exit-is-done recovery minted an extra lease (a retry, not a direct judge): {after}"
        assert after[0][:3] == (lease_id, epoch, session_id)
        # Mutation-sensitive (`bzh:mutation-review-selection`): a restart-resume respawns
        # under a NEW pid; judging an already-declared-done lease directly never does.
        assert after[0][3] == worker_pid, (
            f"the exit-is-done lease was respawned (pid {worker_pid} -> {after[0][3]}) — "
            "the `ended` skip did not fire; it went through restart-resume instead"
        )
        assert _open_resume_intents(runner_dir) == set()

        tree = git_bare(crash_env.origins / "toy-api.git", "log", "--oneline", "--", landed_file)
        commits = [line for line in tree.splitlines() if line.strip()]
        assert len(commits) == 1, f"{landed_file} landed {len(commits)} times on bare main:\n{tree}"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


def test_kill9_runner_daemon_before_commit_declared(crash_env: CrashEnv, tmp_path: Path) -> None:
    """External ``kill -9`` of the runner daemon precisely BEFORE the worker declares its
    commit — the pre-declaration race, pinned deterministically — recovers truthfully
    whether a subsequent attempt declares a commit or produces no code."""
    landed_file = "LANDED-runner-pre-declare.md"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"
    pushed_marker = tmp_path / "pushed.marker"
    go_marker = tmp_path / "go.marker"
    base = git_bare(crash_env.origins / "toy-api.git", "rev-parse", "main")

    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        chunk_id = _ingest_pre_declare_chunk(hub, crash_env.forge, landed_file, pushed_marker, go_marker)
        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=None)

        assert wait_status(hub, chunk_id, {"running"}) == "running"
        lease_id, _epoch, _session_id, worker_pid = _lease_for_chunk(runner_dir, chunk_id)

        # Fence: wait for the push, strictly before the declare — an in-test fence
        # (``bzh:crash-sweep`` property 3), not a race against the worker's pace.
        await_marker(pushed_marker)
        # Property 2: the pre-declaration window is provably open at the kill instant.
        assert not _git_commit_declared(runner_dir, lease_id), "the commit was already declared before the kill"

        runner_proc.kill()
        runner_proc.wait(timeout=10)

        # Release the fence: the orphaned worker's declare now fails against a dead
        # runner and it exits — the race, pinned rather than timed.
        go_marker.write_text("go\n")
        _wait_pid_gone(worker_pid)

        assert _session_ends(runner_dir) == set(), "the orphan recorded a session-end against a dead runner"
        assert not _git_commit_declared(runner_dir, lease_id), "the orphan's declare succeeded against a dead runner"
        _assert_invariants(runner_dir, hub_dir, when="after kill -9 in the pre-declaration window", after_recovery=True)

        runner_proc = start_runner(runner_dir, crash_point=None)
        status = wait_status(hub, chunk_id, {"done", "needs_human"})
        assert status in {"done", "needs_human"}, f"chunk did not converge after runner kill -9: {status}"
        _assert_invariants(runner_dir, hub_dir, when="after runner-daemon recovery", after_recovery=True)

        _assert_delivery_matches_declarations(crash_env, runner_dir, hub_dir, hub, chunk_id, landed_file, base)
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


# --- Graceful restart-resume — re-attach to an in-flight session in place ---


def _hanging_graph_yaml(landed_file: str) -> str:
    """A ``build -> deliver`` graph whose build commits, then ``hang()``s mid-flight.

    The commit lands before the worker blocks, so a graceful restart while it hangs has
    real in-flight work to resume; the build's judgement is a scripted ``pass`` the
    judgement resume emits after the session continues."""
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": build_script(landed_file) + "hang()\n",
                "judgement": {
                    "prompt": "verdict('pass', 'committed before the restart; checks are green')\n",
                    "choices": {
                        "pass": {
                            "description": "The change is committed and the node's checks are green.",
                            "to": "deliver",
                        }
                    },
                },
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "deliver": land_node(),
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


def _ingest_hanging_chunk(hub: httpx2.Client, forge: httpx2.Client, landed_file: str) -> str:
    """Mint the hanging graph and ingest a fresh issue against it to a ready chunk."""
    minted = hub.post("/api/graphs", json={"definition_yaml": _hanging_graph_yaml(landed_file)})
    assert minted.status_code == 201, minted.text
    issue = forge.post(f"/repos/{REPO}/issues", json={"title": landed_file, "body": "a restart-resume chunk"})
    assert issue.status_code == 201, issue.text
    number = issue.json()["number"]
    ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{number}"]})
    assert ingested.status_code == 201, ingested.text
    chunk_id = ingested.json()["chunk_id"]
    # Ingest rests not-ready — promote so the resume scenarios claim it as before.
    assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    assert hub.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready"
    return chunk_id


def _sigint_drain_graph_yaml(landed_file: str) -> str:
    """:func:`_hanging_graph_yaml`'s twin: the build node's whole script runs
    behind :func:`~tests.crash.support.sigint_trap_hang_script`'s SIGINT trap, so a graceful
    shutdown's own signal lands on a script that answers it with a real envelope no matter
    which statement it catches the script mid."""
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": sigint_trap_hang_script(build_script(landed_file)),
                "judgement": {
                    "prompt": "verdict('pass', 'committed before the restart; checks are green')\n",
                    "choices": {
                        "pass": {
                            "description": "The change is committed and the node's checks are green.",
                            "to": "deliver",
                        }
                    },
                },
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "deliver": land_node(),
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


def _ingest_sigint_drain_chunk(hub: httpx2.Client, forge: httpx2.Client, landed_file: str) -> str:
    """Mint the SIGINT-trapping graph and ingest a fresh issue against it to a ready chunk."""
    minted = hub.post("/api/graphs", json={"definition_yaml": _sigint_drain_graph_yaml(landed_file)})
    assert minted.status_code == 201, minted.text
    issue = forge.post(f"/repos/{REPO}/issues", json={"title": landed_file, "body": "a shutdown-drain chunk"})
    assert issue.status_code == 201, issue.text
    number = issue.json()["number"]
    ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{number}"]})
    assert ingested.status_code == 201, ingested.text
    chunk_id = ingested.json()["chunk_id"]
    assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    assert hub.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready"
    return chunk_id


def _usage_fact_cost(runner_dir: Path, lease_id: str, generation: int) -> float | None:
    """The recorded ``cost_usd`` for ``lease_id``'s ``generation``-th spawn/resume usage
    fact — asserts exactly one such fact exists."""
    with _audit_connection(runner_dir) as conn:
        rows = conn.execute(
            select(runner_schema.usage_facts.c.cost_usd)
            .where(runner_schema.usage_facts.c.lease_id == lease_id)
            .where(runner_schema.usage_facts.c.generation == generation)
            .where(runner_schema.usage_facts.c.kind.in_(("spawn", "resume")))
        ).all()
    assert len(rows) == 1, f"expected exactly one spawn/resume usage fact for {lease_id} gen {generation}: {rows}"
    return rows[0][0]


def _runner_store(runner_dir: Path) -> tuple[SqlAlchemyRunnerStore, Engine]:
    """A read store over the runner's sqlite, bound to the runner its registration stored, plus its engine (dispose
    after use)."""
    engine = create_engine_from_url(load_runner_config(runner_dir).db_url)
    return daemon_store(engine), engine


def _open_resume_intents(runner_dir: Path) -> set[str]:
    store, engine = _runner_store(runner_dir)
    try:
        return store.resume_intent_lease_ids()
    finally:
        engine.dispose()


def _lease_for_chunk(runner_dir: Path, chunk_id: str, *, timeout: float = 30.0) -> tuple[str, int, str, int]:
    """Poll until ``chunk_id`` has exactly one spawned lease, and return
    ``(lease_id, epoch, session_id, pid)`` — the identity a deterministic-kill case pins against."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rows = leases_for_chunk(runner_dir, chunk_id)
        if len(rows) == 1 and rows[0][2] is not None and rows[0][3] is not None:
            lease_id, epoch, session_id, pid = rows[0]
            assert session_id is not None and pid is not None
            return lease_id, epoch, session_id, pid
        time.sleep(0.1)
    raise AssertionError(f"chunk {chunk_id} never got a spawned lease within {timeout}s")


def _wait_session_ended(runner_dir: Path, lease_id: str, *, timeout: float = 30.0) -> None:
    """Block until ``lease_id``'s ``SessionEnd`` fact is durable."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if lease_id in _session_ends(runner_dir):
            return
        time.sleep(0.05)
    raise AssertionError(f"lease {lease_id} never recorded a session-end within {timeout}s")


def _git_commit_declared(runner_dir: Path, lease_id: str) -> bool:
    """Whether ``lease_id`` has a durable ``git_commit`` declaration."""
    store, engine = _runner_store(runner_dir)
    try:
        return bool(store.git_commit_declarations_for_lease(lease_id))
    finally:
        engine.dispose()


def _wait_pid_gone(pid: int, *, timeout: float = 30.0) -> None:
    """Block until ``pid`` is no longer a live process — an orphaned worker's exit, observed
    directly rather than inferred from a durable fact it may never get to write."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.05)
    raise AssertionError(f"orphaned worker pid {pid} did not exit within {timeout}s")


def _await_committed(runner_dir: Path, chunk_id: str, landed_file: str, *, timeout: float = 30.0) -> None:
    """Block until the mid-flight build worker has committed **and durably declared** its
    git commit — the declaration, not the bare commit, is the durable
    in-flight fact a resume relies on to submit and land."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        store, engine = _runner_store(runner_dir)
        try:
            committed = any(
                (Path(binding.workdir) / REPO_NAME / landed_file).exists()
                for binding in store.bindings_for_chunk(chunk_id)
            )
            lease = store.active_lease_for_chunk(chunk_id)
            declared = bool(lease and store.git_commit_declarations_for_lease(lease.lease_id))
            if committed and declared:
                return
        finally:
            engine.dispose()
        time.sleep(0.2)
    raise AssertionError(f"build worker never committed+declared {landed_file} before the stop")


def test_graceful_restart_resumes_in_flight_session(crash_env: CrashEnv, tmp_path: Path) -> None:
    """A graceful runner restart re-attaches to its in-flight session in place —
    same lease/epoch/session, only the pid rewritten, no retry consumed, the chunk lands
    once, and the drain-interrupted generation records a real (non-NULL) usage cost."""
    landed_file = "LANDED-restart-resume.md"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"

    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        chunk_id = _ingest_sigint_drain_chunk(hub, crash_env.forge, landed_file)
        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=None)

        # Let the chunk get claimed and the worker reach its commit, then hang mid-flight.
        assert wait_status(hub, chunk_id, {"running"}) == "running"
        _await_committed(runner_dir, chunk_id, landed_file)

        # Gracefully stop the runner: the shutdown hook marks the lease, then the drain
        # SIGINTs its worker group — `terminate` blocks until that's done, worker included.
        terminate(runner_proc)
        before = leases_for_chunk(runner_dir, chunk_id)
        assert len(before) == 1, f"expected one lease before restart, got {before}"
        lease_id, epoch, session_id, pid_before = before[0]
        assert session_id and pid_before is not None
        assert _open_resume_intents(runner_dir) == {lease_id}, "graceful shutdown did not mark a resume-intent"
        _wait_pid_gone(pid_before, timeout=5)  # the drain's own SIGINT, not a leftover orphan

        # Restart: its first tick RESUMEs the session, recording the interrupted generation's
        # usage fact off the stdout file the SIGINT trap wrote before minting the new one.
        runner_proc = start_runner(runner_dir, crash_point=None)
        assert wait_status(hub, chunk_id, {"done"}) == "done", "chunk did not converge after graceful restart"

        # A real cost, parsed from the SIGINT trap's envelope — not the NULL-cost fallback.
        assert _usage_fact_cost(runner_dir, lease_id, 1) is not None, (
            "the SIGINT-interrupted generation recorded no cost — the drain's envelope was lost"
        )

        after = leases_for_chunk(runner_dir, chunk_id)
        # Nothing worked twice: still exactly one lease, same lease/epoch/session — a same-lease
        # resume, not a retry (which would mint a new lease + epoch + session).
        assert len(after) == 1, f"restart-resume minted an extra lease (retry, not resume): {after}"
        r_lease_id, r_epoch, r_session_id, pid_after = after[0]
        assert (r_lease_id, r_epoch, r_session_id) == (lease_id, epoch, session_id)
        assert pid_after != pid_before, "the resumed process pid was not rewritten"
        # The intent was consumed by RESUME.
        assert _open_resume_intents(runner_dir) == set()

        _assert_invariants(runner_dir, hub_dir, when="after graceful restart-resume", after_recovery=True)
        tree = git_bare(crash_env.origins / "toy-api.git", "log", "--oneline", "--", landed_file)
        commits = [line for line in tree.splitlines() if line.strip()]
        assert len(commits) == 1, f"{landed_file} landed {len(commits)} times on bare main:\n{tree}"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


# --- Ungraceful restart-resume — crash mid-work, no graceful marker ---


def _session_ends(runner_dir: Path) -> set[str]:
    store, engine = _runner_store(runner_dir)
    try:
        return store.session_ended_lease_ids()
    finally:
        engine.dispose()


def test_kill9_runner_resumes_in_flight_session(crash_env: CrashEnv, tmp_path: Path) -> None:
    """An involuntary ``kill -9`` mid-build (no graceful marker) still re-attaches the session
    — startup crash-recovery finds the killed-mid-work lease itself and routes it
    to the same RESUME the graceful path uses, landing the chunk exactly once."""
    landed_file = "LANDED-crash-resume.md"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"

    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        chunk_id = _ingest_hanging_chunk(hub, crash_env.forge, landed_file)
        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=None)

        # Let the chunk get claimed and the worker reach its commit, then hang mid-flight.
        assert wait_status(hub, chunk_id, {"running"}) == "running"
        _await_committed(runner_dir, chunk_id, landed_file)
        before = leases_for_chunk(runner_dir, chunk_id)
        assert len(before) == 1, f"expected one lease before the crash, got {before}"
        lease_id, epoch, session_id, pid_before = before[0]
        assert session_id and pid_before is not None

        # kill -9 the whole tree, runner and worker, so neither a graceful resume-intent
        # marker nor a session-end fact is written — a faithful reboot mid-run.
        runner_proc.kill()
        runner_proc.wait(timeout=10)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid_before, signal.SIGKILL)

        assert _open_resume_intents(runner_dir) == set(), "an ungraceful kill must leave no graceful marker"
        assert _session_ends(runner_dir) == set(), "a worker killed mid-work must record no session-end"
        _assert_invariants(
            runner_dir, hub_dir, when="after ungraceful kill -9 of the runner mid-build", after_recovery=True
        )

        # Restart: `host` runs startup crash-recovery (marks the killed-mid-work lease), then the
        # first tick's RESUME re-attaches the same session in place.
        runner_proc = start_runner(runner_dir, crash_point=None)
        assert wait_status(hub, chunk_id, {"done"}) == "done", "chunk did not converge after ungraceful restart"

        after = leases_for_chunk(runner_dir, chunk_id)
        # Nothing worked twice: still exactly one lease, same lease/epoch/session — a same-lease
        # resume with no retry, reached with no graceful marker to hand it off.
        assert len(after) == 1, f"crash-resume minted an extra lease (retry, not resume): {after}"
        r_lease_id, r_epoch, r_session_id, pid_after = after[0]
        assert (r_lease_id, r_epoch, r_session_id) == (lease_id, epoch, session_id)
        assert pid_after != pid_before, "the resumed process pid was not rewritten"
        assert _open_resume_intents(runner_dir) == set(), "the crash resume-intent was not cleared after recovery"

        _assert_invariants(runner_dir, hub_dir, when="after ungraceful crash restart-resume", after_recovery=True)
        tree = git_bare(crash_env.origins / "toy-api.git", "log", "--oneline", "--", landed_file)
        commits = [line for line in tree.splitlines() if line.strip()]
        assert len(commits) == 1, f"{landed_file} landed {len(commits)} times on bare main:\n{tree}"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


@pytest.mark.parametrize(
    ("point", "replacement"),
    [(point, False) for point in _BINDING_RECOVERY_SWEEP]
    + [(point, True) for point in _BINDING_RECOVERY_SWEEP if point == "binding-recovery.after-hub-release"],
)
def test_kill9_at_binding_recovery_crash_point(
    crash_env: CrashEnv, tmp_path: Path, point: str, replacement: bool
) -> None:
    """Replay the captured route after each durable boundary, without touching its provider allocation."""
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"
    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        landed_file = f"RECOVERY-{point.replace('.', '_')}.md"
        chunk_id = _ingest_hanging_chunk(hub, crash_env.forge, landed_file)
        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=None)
        assert wait_status(hub, chunk_id, {"running"}) == "running"
        _await_committed(runner_dir, chunk_id, landed_file)
        runner = runner_api(runner_dir, await_host(runner_dir, runner_proc))
        try:
            response = runner.patch("/api/runner", json={"paused": True, "by": "crash-sweep"})
            assert response.status_code == 200, response.text
        finally:
            runner.close()
        config = load_host_config(runner_dir)
        runner_id = config.runners[0].id
        assert runner_id is not None
        token = opened_hub_token(config.root, config.db_url, runner_id, environ=os.environ)
        response = hub.get(
            "/api/fleet/chunk-statuses",
            params={"chunk_id": chunk_id},
            headers={"Authorization": f"Bearer {token.value}"},
        )
        assert response.status_code == 200, response.text
        route = response.json()[0]
        assert route["route_id"] and route["route_workspace_id"] and route["route_environment_ids"]
        before = leases_for_chunk(runner_dir, chunk_id)
        assert len(before) == 1
        lease_id = before[0][0]
        with _audit_connection(runner_dir) as conn:
            lease = conn.execute(select(runner_schema.leases).where(runner_schema.leases.c.lease_id == lease_id)).one()
            bindings = conn.execute(
                select(runner_schema.env_bindings)
                .where(runner_schema.env_bindings.c.chunk_id == chunk_id)
                .order_by(runner_schema.env_bindings.c.id)
            ).all()
        assert lease.pid and lease.process_start_time and lease.pgid and lease.pgid != os.getpgrp()
        assert len(bindings) == 1
        assert {b.environment_id for b in bindings} == set(route["route_environment_ids"])
        originals = [Path(b.workdir) for b in bindings]
        assert all(p.is_relative_to(crash_env.workspace) and (p / ".blizzard-active").exists() for p in originals)

        # Stop only this fixture's processes, then replace its local binding with another
        # managed allocation under the same scratch workspace. The hub route is untouched.
        runner_proc.kill()
        runner_proc.wait(timeout=10)
        if LinuxProcessProbe().is_alive(lease.pid, lease.process_start_time):
            assert os.getpgid(lease.pid) == lease.pgid
            os.killpg(lease.pgid, signal.SIGKILL)
        stale = [crash_env.workspace / f"stale-{chunk_id}-{index}" for index in range(2)]
        for path in stale:
            path.mkdir()
            (path / ".blizzard-basic-env").write_text(chunk_id)
            (path / ".blizzard-active").touch()
        engine = create_engine_from_url(load_runner_config(runner_dir).db_url)
        try:
            with engine.begin() as conn:
                binding = bindings[0]
                conn.execute(
                    update(runner_schema.env_bindings)
                    .where(runner_schema.env_bindings.c.id == binding.id)
                    .where(runner_schema.env_bindings.c.runner_id == binding.runner_id)
                    .values(environment_id=stale[0].name, workdir=str(stale[0]))
                )
            daemon_store(engine).record_binding(
                chunk_id=chunk_id,
                environment_id=stale[1].name,
                workdir=str(stale[1]),
                bound_at=SystemClock().now(),
                workspace_id=binding.workspace_id,
                project_id=binding.project_id,
            )
        finally:
            engine.dispose()
        with _audit_connection(runner_dir) as conn:
            binding_ids = list(
                conn.execute(
                    select(runner_schema.env_bindings.c.id)
                    .where(runner_schema.env_bindings.c.chunk_id == chunk_id)
                    .order_by(runner_schema.env_bindings.c.id)
                ).scalars()
            )

        runner_proc = start_runner(runner_dir, crash_point=point)
        assert wait_death(runner_proc) == -9, f"runner did not reach {point}"
        with _audit_connection(runner_dir) as conn:
            intent = conn.execute(
                select(runner_schema.binding_recoveries).where(runner_schema.binding_recoveries.c.chunk_id == chunk_id)
            ).one()
        assert (intent.lease_id, intent.route_id, intent.epoch, intent.workspace_id) == (
            lease_id,
            route["route_id"],
            route["latest_epoch"],
            route["route_workspace_id"],
        )
        assert set(json.loads(intent.environment_ids)) == set(route["route_environment_ids"])
        assert json.loads(intent.binding_ids) == binding_ids
        assert all((p / ".blizzard-active").exists() for p in originals)
        if point in ("binding-recovery.after-first-binding-release", "binding-recovery.after-binding-release"):
            with _audit_connection(runner_dir) as conn:
                released = set(
                    conn.execute(
                        select(runner_schema.binding_releases.c.environment_id).where(
                            runner_schema.binding_releases.c.chunk_id == chunk_id
                        )
                    ).scalars()
                )
                closed = conn.execute(
                    select(runner_schema.lease_closures).where(runner_schema.lease_closures.c.lease_id == lease_id)
                ).all()
            held = {p.name for p in stale} - released
            assert len(held) == (1 if point == "binding-recovery.after-first-binding-release" else 0)
            assert {p.name for p in stale if (p / ".blizzard-active").exists()} == held
            assert not closed, "the lease closed before the kill"
        _assert_invariants(runner_dir, hub_dir, when=f"after kill at {point}", after_recovery=False)

        replacement_path = crash_env.workspace / f"replacement-{chunk_id}"
        replacement_route = None
        if replacement:
            # The release committed but its response was lost. Claim again before the old
            # runner can replay, so its recovery must clean only its captured local tenure.
            assert wait_status(hub, chunk_id, {"ready"}) == "ready"
            replacement_path.mkdir()
            (replacement_path / ".blizzard-basic-env").write_text(chunk_id)
            (replacement_path / ".blizzard-active").touch()
            response = hub.post(
                "/api/fleet/routes",
                headers={"Authorization": f"Bearer {token.value}"},
                json={
                    "chunk_id": chunk_id,
                    "workspace_id": route["route_workspace_id"],
                    "environment_ids": [replacement_path.name],
                },
            )
            assert response.status_code == 201, response.text
            response = hub.get(
                "/api/fleet/chunk-statuses",
                params={"chunk_id": chunk_id},
                headers={"Authorization": f"Bearer {token.value}"},
            )
            assert response.status_code == 200, response.text
            replacement_route = response.json()[0]
            assert replacement_route["route_id"] != route["route_id"]
            assert replacement_route["route_environment_ids"] == [replacement_path.name]

        runner_proc = start_runner(runner_dir, crash_point=None)

        def recovered() -> bool:
            with _audit_connection(runner_dir) as conn:
                return bool(
                    conn.execute(
                        select(runner_schema.binding_recovery_completions.c.chunk_id).where(
                            runner_schema.binding_recovery_completions.c.chunk_id == chunk_id
                        )
                    ).first()
                )

        await_true(recovered, "binding recovery did not complete")
        if replacement_route is None:
            assert wait_status(hub, chunk_id, {"ready"}) == "ready"
        else:
            response = hub.get(
                "/api/fleet/chunk-statuses",
                params={"chunk_id": chunk_id},
                headers={"Authorization": f"Bearer {token.value}"},
            )
            assert response.status_code == 200, response.text
            current = response.json()[0]
            assert current["route_id"] == replacement_route["route_id"]
            assert current["route_environment_ids"] == [replacement_path.name]
            assert (replacement_path / ".blizzard-active").exists()
        assert len(leases_for_chunk(runner_dir, chunk_id)) == 1, "recovery launched a duplicate lease"
        with _audit_connection(runner_dir) as conn:
            closures = conn.execute(
                select(runner_schema.lease_closures).where(runner_schema.lease_closures.c.lease_id == lease_id)
            ).all()
            releases = conn.execute(
                select(runner_schema.binding_releases).where(runner_schema.binding_releases.c.chunk_id == chunk_id)
            ).all()
            invocations = conn.execute(
                select(runner_schema.invocation_boundaries).where(
                    runner_schema.invocation_boundaries.c.lease_id == lease_id
                )
            ).all()
        assert len(closures) == 1
        assert len(invocations) == 1, "recovery relaunched the dormant lease"
        assert len(releases) == 2 and {r.environment_id for r in releases} == {p.name for p in stale}
        assert all(not (p / ".blizzard-active").exists() for p in stale)
        assert all((p / ".blizzard-active").exists() for p in originals), "route allocation released"
        _assert_invariants(runner_dir, hub_dir, when=f"after recovery past {point}", after_recovery=True)
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


@pytest.mark.parametrize("point", _RESUME_SWEEP)
def test_kill9_at_resume_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` at a RESUME boundary (armed on the restart) still re-attaches exactly once —
    a second, unarmed restart converges to ``done`` under the same lease/epoch/session, with
    invariants green."""
    landed_file = f"LANDED-resume-{point.replace('.', '_')}.md"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"

    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        chunk_id = _ingest_hanging_chunk(hub, crash_env.forge, landed_file)
        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=None)

        # Let the worker reach its commit and hang mid-flight, then gracefully stop to mark the lease.
        assert wait_status(hub, chunk_id, {"running"}) == "running"
        _await_committed(runner_dir, chunk_id, landed_file)
        terminate(runner_proc)
        before = leases_for_chunk(runner_dir, chunk_id)
        assert len(before) == 1, f"expected one lease before restart, got {before}"
        lease_id, epoch, session_id, _pid_before = before[0]
        assert _open_resume_intents(runner_dir) == {lease_id}, "graceful shutdown did not mark a resume-intent"

        # Restart ARMED at the resume boundary: the first tick's RESUME reaches it and self-SIGKILLs.
        runner_proc = start_runner(runner_dir, crash_point=point)
        code = wait_death(runner_proc)
        assert code == -9, f"armed runner at {point} exited {code}, not SIGKILL (-9); point never reached?"
        _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)

        # Restart UNARMED: RESUME recovers and the chunk converges — exactly once, still one lease.
        runner_proc = start_runner(runner_dir, crash_point=None)
        assert wait_status(hub, chunk_id, {"done"}) == "done", f"chunk did not converge after kill at {point}"

        after = leases_for_chunk(runner_dir, chunk_id)
        # Same-lease resume across the crash: no extra lease minted (that would be a retry), and the
        # lease/epoch/session are the ones marked before the restart — the pid is the only rewrite.
        assert len(after) == 1, f"resume across a crash at {point} minted an extra lease (retry): {after}"
        assert (after[0][0], after[0][1], after[0][2]) == (lease_id, epoch, session_id)
        assert _wait_for_cleared_resume_intents(runner_dir) == set(), "the resume-intent was not cleared after recovery"
        _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)
        tree = git_bare(crash_env.origins / "toy-api.git", "log", "--oneline", "--", landed_file)
        commits = [line for line in tree.splitlines() if line.strip()]
        assert len(commits) == 1, f"{landed_file} landed {len(commits)} times on bare main:\n{tree}"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


# --- The same generic/resume windows, reached under an OpenCode lineage ---------------


def _ingest_opencode_chunk(hub: httpx2.Client, forge: httpx2.Client, landed_file: str) -> str:
    """:func:`_ingest_chunk`'s twin, minting :func:`opencode_graph_yaml` instead of
    :func:`graph_yaml` — an OpenCode-lineage ``build`` node opens the SAME
    harness-neutral ``spawn.*``/``advance.*`` windows under that lineage."""
    minted = hub.post("/api/graphs", json={"definition_yaml": opencode_graph_yaml(landed_file)})
    assert minted.status_code == 201, minted.text
    issue = forge.post(f"/repos/{REPO}/issues", json={"title": landed_file, "body": "an OpenCode crash-sweep chunk"})
    assert issue.status_code == 201, issue.text
    number = issue.json()["number"]
    ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{number}"]})
    assert ingested.status_code == 201, ingested.text
    chunk_id = ingested.json()["chunk_id"]
    assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    assert hub.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready"
    return chunk_id


def _lease_harness_ids_for_chunk(runner_dir: Path, chunk_id: str) -> set[str | None]:
    """Every distinct ``harness_id`` recorded across ``chunk_id``'s leases — confirms a
    convergence landed under the lineage a scenario armed, not a silent fallback to
    another harness, regardless of whether the point's own recovery path re-mints a fresh
    lease (a generic point's retry) or resumes the same one (a resume point)."""
    with _audit_connection(runner_dir) as conn:
        rows = conn.execute(
            select(runner_schema.leases.c.harness_id).where(runner_schema.leases.c.chunk_id == chunk_id)
        ).all()
    assert rows, f"no leases recorded for chunk {chunk_id}"
    return {row[0] for row in rows}


@pytest.mark.parametrize("point", _OPENCODE_GENERIC_SWEEP)
def test_kill9_at_crash_point_under_opencode(
    crash_env: CrashEnv, tmp_path: Path, point: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """:func:`test_kill9_at_crash_point`'s twin under an OpenCode lineage — the same
    ``spawn.*``/``advance.*`` windows a Claude-Code graph never reaches under OpenCode,
    armed here against :func:`opencode_graph_yaml`'s ``build`` node instead."""
    landed_file = f"LANDED-OPENCODE-{point.replace('.', '_')}.md"
    ambient_data = tmp_path / "ambient-data"
    seed_store(ambient_data / "opencode" / "opencode.db", key="migration.v1-v2")
    monkeypatch.setenv("XDG_DATA_HOME", str(ambient_data))
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"
    base = git_bare(crash_env.origins / "toy-api.git", "rev-parse", "main")

    # Every named point here fires in the RUNNER's loop (`src/winter_fleet/runner/lifecycle/`), never the hub.
    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        chunk_id = _ingest_opencode_chunk(hub, crash_env.forge, landed_file)

        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=point)

        # Wait for the armed runner to reach its point and self-SIGKILL.
        code = wait_death(runner_proc)
        assert code == -9, (
            f"armed runner at {point} exited {code}, not SIGKILL (-9) under OpenCode; point never reached — "
            "harness selection may have silently fallen back to Claude Code"
        )

        _assert_invariants(
            runner_dir, hub_dir, when=f"immediately after OpenCode kill at {point}", after_recovery=False
        )

        runner_proc = start_runner(runner_dir, crash_point=None)

        status = wait_status(hub, chunk_id, {"done", "stopped", "needs_human"})
        assert status == "done", f"chunk did not converge to done after OpenCode kill at {point} (last {status!r})"

        _assert_invariants(runner_dir, hub_dir, when=f"after OpenCode convergence past {point}", after_recovery=True)

        # Every lease recorded for this chunk, not just the last, must carry the OpenCode
        # harness — a silent fall-back to Claude Code would still land the file.
        assert _lease_harness_ids_for_chunk(runner_dir, chunk_id) == {OPENCODE_HARNESS_ID}, (
            f"a lease that converged past {point} was not recorded under the OpenCode harness"
        )

        # Exactly-once delivery: the file is reachable from bare main exactly once.
        tree = git_bare(crash_env.origins / "toy-api.git", "log", "--oneline", "--", landed_file)
        commits = [line for line in tree.splitlines() if line.strip()]
        if point.startswith("spawn."):
            _assert_delivery_matches_declarations(crash_env, runner_dir, hub_dir, hub, chunk_id, landed_file, base)
        else:
            assert len(commits) == 1, f"{landed_file} landed {len(commits)} times on bare main:\n{tree}"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


def _opencode_hanging_graph_yaml(landed_file: str) -> str:
    """:func:`_hanging_graph_yaml`'s twin under an OpenCode lineage: the same
    commit-then-``hang()`` ``build -> deliver`` shape, with ``build`` resuming
    :data:`OPENCODE_SESSION_NAME` so the session a restart re-attaches is OpenCode's own —
    what opens the `resume.wake.*`/`resume.after-*` windows under that lineage instead of
    Claude Code's."""
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "sessions": {OPENCODE_SESSION_NAME: {"harnesses": ["opencode"]}},
        "nodes": {
            "build": {
                "executor": "runner",
                "session": f"resume:{OPENCODE_SESSION_NAME}",
                "prompt": opencode_build_script(landed_file) + "hang()\n",
                "judgement": {
                    "prompt": "verdict('pass', 'committed before the restart; checks are green')\n",
                    "choices": {
                        "pass": {
                            "description": "The change is committed and the node's checks are green.",
                            "to": "deliver",
                        }
                    },
                },
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "deliver": land_node(),
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


def _ingest_opencode_hanging_chunk(hub: httpx2.Client, forge: httpx2.Client, landed_file: str) -> str:
    """:func:`_ingest_hanging_chunk`'s twin, minting :func:`_opencode_hanging_graph_yaml`."""
    minted = hub.post("/api/graphs", json={"definition_yaml": _opencode_hanging_graph_yaml(landed_file)})
    assert minted.status_code == 201, minted.text
    issue = forge.post(f"/repos/{REPO}/issues", json={"title": landed_file, "body": "an OpenCode restart-resume chunk"})
    assert issue.status_code == 201, issue.text
    number = issue.json()["number"]
    ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{number}"]})
    assert ingested.status_code == 201, ingested.text
    chunk_id = ingested.json()["chunk_id"]
    assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    assert hub.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready"
    return chunk_id


@pytest.mark.parametrize("point", _OPENCODE_RESUME_SWEEP)
def test_kill9_at_resume_crash_point_under_opencode(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """:func:`test_kill9_at_resume_crash_point`'s twin under an OpenCode lineage — a
    kill at a resume boundary still re-attaches exactly once, converging under the same
    lease/epoch/session and the same (OpenCode) harness."""
    landed_file = f"LANDED-OPENCODE-resume-{point.replace('.', '_')}.md"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"

    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        chunk_id = _ingest_opencode_hanging_chunk(hub, crash_env.forge, landed_file)
        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=None)

        # Let the OpenCode worker reach its commit and hang mid-flight, then gracefully stop
        # to mark the lease for restart-resume.
        assert wait_status(hub, chunk_id, {"running"}) == "running"
        _await_committed(runner_dir, chunk_id, landed_file)
        assert _lease_harness_ids_for_chunk(runner_dir, chunk_id) == {OPENCODE_HARNESS_ID}, (
            "the hanging build's own fresh mint was not dispatched to the OpenCode harness"
        )
        terminate(runner_proc)
        before = leases_for_chunk(runner_dir, chunk_id)
        assert len(before) == 1, f"expected one lease before restart, got {before}"
        lease_id, epoch, session_id, _pid_before = before[0]
        assert _open_resume_intents(runner_dir) == {lease_id}, "graceful shutdown did not mark a resume-intent"

        # Restart ARMED at the resume boundary: the first tick's RESUME reaches it (against the
        # OpenCode session) and self-SIGKILLs.
        runner_proc = start_runner(runner_dir, crash_point=point)
        code = wait_death(runner_proc)
        assert code == -9, (
            f"armed runner at {point} exited {code}, not SIGKILL (-9) under OpenCode; point never reached?"
        )
        _assert_invariants(
            runner_dir, hub_dir, when=f"immediately after OpenCode kill at {point}", after_recovery=False
        )

        # Restart UNARMED: RESUME recovers and the chunk converges — exactly once, still one lease.
        runner_proc = start_runner(runner_dir, crash_point=None)
        assert wait_status(hub, chunk_id, {"done"}) == "done", f"chunk did not converge after OpenCode kill at {point}"

        after = leases_for_chunk(runner_dir, chunk_id)
        assert len(after) == 1, f"resume across an OpenCode crash at {point} minted an extra lease (retry): {after}"
        assert (after[0][0], after[0][1], after[0][2]) == (lease_id, epoch, session_id)
        assert _wait_for_cleared_resume_intents(runner_dir) == set(), "the resume-intent was not cleared after recovery"
        # Convergence stayed on the OpenCode lineage the whole way through the crash — never a
        # silent re-mint under a different (e.g. default Claude Code) harness.
        assert _lease_harness_ids_for_chunk(runner_dir, chunk_id) == {OPENCODE_HARNESS_ID}, (
            f"convergence past {point} lost the OpenCode lineage — the resumed lease's harness changed"
        )
        _assert_invariants(runner_dir, hub_dir, when=f"after OpenCode convergence past {point}", after_recovery=True)
        tree = git_bare(crash_env.origins / "toy-api.git", "log", "--oneline", "--", landed_file)
        commits = [line for line in tree.splitlines() if line.strip()]
        assert len(commits) == 1, f"{landed_file} landed {len(commits)} times on bare main:\n{tree}"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


# --- Live detach recovery — the abandon crash point ---


def _ingest_abandon_chunk(hub: httpx2.Client, forge: httpx2.Client, landed_file: str, marker: Path) -> str:
    """Mint the hang-once graph and ingest a fresh issue against it to a ready chunk."""
    minted = hub.post("/api/graphs", json={"definition_yaml": abandon_graph_yaml(landed_file, marker)})
    assert minted.status_code == 201, minted.text
    issue = forge.post(f"/repos/{REPO}/issues", json={"title": landed_file, "body": "an abandon-crash chunk"})
    assert issue.status_code == 201, issue.text
    number = issue.json()["number"]
    ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{number}"]})
    assert ingested.status_code == 201, ingested.text
    chunk_id = ingested.json()["chunk_id"]
    assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202  # rests not-ready otherwise
    return chunk_id


def _wait_for_cleared_resume_intents(runner_dir: Path, *, timeout: float = 30.0) -> set[str]:
    """Poll until no resume-intent is open, or the timeout elapses (return whatever was last seen).

    Abandon, pause-park and preempt each write their resume-clear one statement *after* the
    closure, so a read taken the instant that closure lands can still legitimately see it open."""
    deadline = time.monotonic() + timeout
    intents = _open_resume_intents(runner_dir)
    while intents and time.monotonic() < deadline:
        time.sleep(0.25)
        intents = _open_resume_intents(runner_dir)
    return intents


@pytest.mark.parametrize("point", _ABANDON_SWEEP)
def test_kill9_at_abandon_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` anywhere inside the abandon — before its release, or after it and before
    the closure — recovers through restart-resume's path, not REAP's: the lease closes
    ``released``, and the chunk is re-claimable and lands exactly once."""
    landed_file = f"LANDED-{point.replace('.', '_')}.md"
    marker = tmp_path / "hang-once.marker"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"

    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        chunk_id = _ingest_abandon_chunk(hub, crash_env.forge, landed_file, marker)
        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        # Armed from the start, but unarmed in effect until a live PULL discovers the
        # detach and reaches `point` inside the abandon it triggers.
        runner_proc = start_runner(runner_dir, crash_point=point)

        assert wait_status(hub, chunk_id, {"running"}) == "running"
        # Wait for the marker, not just the committed file — see `_await_marker`.
        await_marker(marker)
        before = leases_for_chunk(runner_dir, chunk_id)
        assert len(before) == 1, f"expected one lease before detach, got {before}"
        lease_id_before, _epoch_before, _session_before, pid_before = before[0]
        assert pid_before is not None
        assert _session_ends(runner_dir) == set(), "the hung worker must not have declared done yet"

        # The operator detaches the running chunk — a live route release, not a requeue.
        detached = hub.post(f"/api/chunks/{chunk_id}/detach")
        assert detached.status_code == 202, detached.text
        assert hub.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready", "detach did not release the route"

        # The armed runner's next PULL learns of the detach, kills the hung worker, and self-SIGKILLs
        # at `point` — before the environments are released, or after them and before the closure.
        code = wait_death(runner_proc)
        assert code == -9, f"armed runner at {point} exited {code}, not SIGKILL (-9); point never reached?"
        _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)
        # The kill (not the mock harness's own SessionEnd hook) is what ended the worker — a
        # SIGKILL is uncatchable, so no session-end fact was recorded for it.
        assert _session_ends(runner_dir) == set(), "a SIGKILL'd worker must record no session-end"

        # Restart UNARMED: startup crash-recovery must read the dead pid's fresh-at-crash heartbeat
        # as resumable (not stale), mark it, and RESUME must re-run the abandon idempotently.
        runner_proc = start_runner(runner_dir, crash_point=None)
        reason = wait_for_closure(runner_dir, lease_id_before)
        assert reason == "released", (
            f"the original lease closed {reason!r}, not 'released' — the abandon window was not "
            "recovered via RESUME (a REAP-retry here would consume a retry instead of releasing)"
        )
        assert _wait_for_cleared_resume_intents(runner_dir) == set(), "the resume-intent was not cleared after recovery"

        # Re-claimable: the same (only) runner picks the now-ready chunk back up fresh and, this
        # time past the marker, runs it to completion rather than hanging again.
        assert wait_status(hub, chunk_id, {"done"}) == "done", f"chunk did not converge after kill at {point}"
        after = leases_for_chunk(runner_dir, chunk_id)
        assert len(after) == 2, f"expected the original (released) lease plus one fresh re-claim: {after}"
        lease_ids_after = {row[0] for row in after}
        assert lease_id_before in lease_ids_after
        fresh_lease_id = next(lid for lid in lease_ids_after if lid != lease_id_before)
        assert _closure_reason(runner_dir, fresh_lease_id) == "transitioned", "the fresh re-claim did not land cleanly"

        _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)
        tree = git_bare(crash_env.origins / "toy-api.git", "log", "--oneline", "--", landed_file)
        commits = [line for line in tree.splitlines() if line.strip()]
        assert len(commits) == 1, f"{landed_file} landed {len(commits)} times on bare main:\n{tree}"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


# --- Operator chunk pause — the pause-park crash point ---


def _open_pause_parks(runner_dir: Path) -> set[str]:
    store, engine = _runner_store(runner_dir)
    try:
        return store.pause_parked_lease_ids()
    finally:
        engine.dispose()


@pytest.mark.parametrize("point", _PAUSE_SWEEP)
def test_kill9_at_pause_park_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` between a paused worker's interrupt and its durable park still keeps the
    claim — recovery parks the chunk rather than abandoning it, and the resumed
    session lands exactly once under the same lease, no retry consumed."""
    landed_file = f"LANDED-{point.replace('.', '_')}.md"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"

    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        # The hanging graph: the worker commits, then hangs — real in-flight work to pause.
        chunk_id = _ingest_hanging_chunk(hub, crash_env.forge, landed_file)
        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        # Armed from the start: unarmed in effect until a live PULL discovers the pause and
        # reaches `point` inside the park it triggers.
        runner_proc = start_runner(runner_dir, crash_point=point)

        assert wait_status(hub, chunk_id, {"running"}) == "running"
        _await_committed(runner_dir, chunk_id, landed_file)
        before = leases_for_chunk(runner_dir, chunk_id)
        assert len(before) == 1, f"expected one lease before the pause, got {before}"
        lease_id, epoch, session_id, pid_before = before[0]
        assert session_id and pid_before is not None

        # The operator pauses the running chunk — a claim-keeping brake, not a detach.
        paused = hub.post(f"/api/chunks/{chunk_id}/pause", json={"by": "crash-sweep"})
        assert paused.status_code == 202, paused.text

        # The armed runner's next PULL kills the hung worker and self-SIGKILLs before the park.
        code = wait_death(runner_proc)
        assert code == -9, f"armed runner at {point} exited {code}, not SIGKILL (-9); point never reached?"
        _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)
        assert _open_pause_parks(runner_dir) == set(), "the park was durable — the crash point fired too late"
        assert _session_ends(runner_dir) == set(), "a SIGKILL'd worker must record no session-end"

        # Restart UNARMED: recovery must re-run the park, NOT abandon the chunk.
        runner_proc = start_runner(runner_dir, crash_point=None)
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline and _open_pause_parks(runner_dir) != {lease_id}:
            time.sleep(0.25)
        assert _open_pause_parks(runner_dir) == {lease_id}, (
            "the paused lease was never re-parked after the crash — recovery abandoned the chunk "
            "instead of keeping the claim (the issue #46 RESUME fix regressed?)"
        )
        # The claim survived the crash: no closure at all, and emphatically not `released`.
        assert _closure_reason(runner_dir, lease_id) is None, "recovery closed the paused lease — pause became detach"
        assert hub.get(f"/api/chunks/{chunk_id}").json()["status"] == "paused"
        assert _wait_for_cleared_resume_intents(runner_dir) == set(), "the resume-intent was not cleared after recovery"
        _assert_invariants(
            runner_dir, hub_dir, when=f"after the pause-park recovered past {point}", after_recovery=True
        )

        # The operator resumes: the SAME session finishes the work it was paused mid-way through.
        resumed = hub.post(f"/api/chunks/{chunk_id}/resume", json={"by": "crash-sweep"})
        assert resumed.status_code == 202, resumed.text
        assert wait_status(hub, chunk_id, {"done"}) == "done", f"chunk did not converge after kill at {point}"

        after = leases_for_chunk(runner_dir, chunk_id)
        # Nothing worked twice: still exactly one lease, same lease/epoch/session — the pause cost
        # the chunk a process, not an attempt (a retry would have minted a second lease).
        assert len(after) == 1, f"the pause/resume cycle minted an extra lease (retry, not resume): {after}"
        assert (after[0][0], after[0][1], after[0][2]) == (lease_id, epoch, session_id)
        _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)
        tree = git_bare(crash_env.origins / "toy-api.git", "log", "--oneline", "--", landed_file)
        commits = [line for line in tree.splitlines() if line.strip()]
        assert len(commits) == 1, f"{landed_file} landed {len(commits)} times on bare main:\n{tree}"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


# --- Usage-limit park — the usagelimit.* crash points ---


def _ingest_usage_limited_chunk(hub: httpx2.Client, forge: httpx2.Client, landed_file: str) -> str:
    """Mint the worker-side usage-limit graph and ingest a fresh issue against it to a ready
    chunk — the entry node's own generation exits usage-limited, never reaching a judge."""
    minted = hub.post("/api/graphs", json={"definition_yaml": usage_limited_graph_yaml(landed_file)})
    assert minted.status_code == 201, minted.text
    issue = forge.post(f"/repos/{REPO}/issues", json={"title": landed_file, "body": "a usage-limit crash chunk"})
    assert issue.status_code == 201, issue.text
    number = issue.json()["number"]
    ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{number}"]})
    assert ingested.status_code == 201, ingested.text
    chunk_id = ingested.json()["chunk_id"]
    assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    assert hub.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready"
    return chunk_id


def _ingest_usage_limited_judge_chunk(hub: httpx2.Client, forge: httpx2.Client, landed_file: str, marker: Path) -> str:
    """Mint the judge-side usage-limit graph and ingest a fresh issue against it to a ready
    chunk — the worker commits and exits cleanly; its judge elicitation is the one that exits
    usage-limited, on its first call only (``marker`` gates the resumed elicitation's verdict)."""
    minted = hub.post("/api/graphs", json={"definition_yaml": usage_limited_judge_graph_yaml(landed_file, marker)})
    assert minted.status_code == 201, minted.text
    issue = forge.post(f"/repos/{REPO}/issues", json={"title": landed_file, "body": "a usage-limit judge crash chunk"})
    assert issue.status_code == 201, issue.text
    number = issue.json()["number"]
    ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{number}"]})
    assert ingested.status_code == 201, ingested.text
    chunk_id = ingested.json()["chunk_id"]
    assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    assert hub.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready"
    return chunk_id


def _usage_limit_mark_count(runner_dir: Path) -> int:
    """Every mark on the subscription the runner spends."""
    with _audit_connection(runner_dir) as conn:
        return len(conn.execute(select(runner_schema.subscription_usage_limits.c.id)).all())


def _clear_subscription_floor(runner_dir: Path, host_url: str) -> None:
    """Open the floor of the subscription the runner spends through the host's clear route."""
    slug = load_runner_config(runner_dir).subscriptions[0].slug
    with httpx2.Client(base_url=host_url, timeout=30.0) as host:
        host.post(f"/api/host/subscriptions/{slug}/floor/clear", json={"by": "crash-sweep"}).raise_for_status()


@pytest.mark.parametrize("point", _USAGE_LIMIT_SWEEP)
def test_kill9_at_usage_limit_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` between the usage-limit mark and its durable park still keeps the claim —
    recovery replays the mark as a no-op and re-parks the lease rather than abandoning it, no
    brake is ever engaged, and the floor opening resumes the same lease in place, no retry
    consumed. Unlike the operator
    pause-park scenario, nothing external triggers this: the runner discovers the limit itself
    from the exited generation's own transcript, with no hub-side pause API call at all. Swept
    over both of the family's members: the worker-side window (an exited worker generation is
    the one classified) and the judge-side window (its judge elicitation is), each needing its
    own chunk shape since the two exits happen on different invocations."""
    is_judge = point.startswith("usagelimit.judge")
    landed_file = f"LANDED-{point.replace('.', '_')}.md"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"

    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    runner: httpx2.Client | None = None
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        if is_judge:
            marker = tmp_path / "judge-usage-limit-seen"
            chunk_id = _ingest_usage_limited_judge_chunk(hub, crash_env.forge, landed_file, marker)
        else:
            chunk_id = _ingest_usage_limited_chunk(hub, crash_env.forge, landed_file)
        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        # Armed from the start: unarmed in effect until the runner's own ADVANCE step
        # classifies the exited generation and reaches `point` inside the park it triggers.
        runner_proc = start_runner(runner_dir, crash_point=point)

        assert wait_status(hub, chunk_id, {"running"}) == "running"
        if is_judge:
            # The worker's own commit must land before the judge elicitation that follows it
            # is the one racing the crash point.
            _await_committed(runner_dir, chunk_id, landed_file)
        before = _lease_for_chunk(runner_dir, chunk_id)
        lease_id, epoch, session_id, _pid_before = before

        # The armed runner classifies the usage-limited exit, marks the limit on the subscription it
        # spends, and self-SIGKILLs before the park is durable — no external pause call at all.
        code = wait_death(runner_proc)
        assert code == -9, f"armed runner at {point} exited {code}, not SIGKILL (-9); point never reached?"
        _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)
        assert _open_pause_parks(runner_dir) == set(), "the park was durable — the crash point fired too late"

        # Restart UNARMED: recovery must re-run the park, NOT abandon the chunk.
        runner_proc = start_runner(runner_dir, crash_point=None)
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline and _open_pause_parks(runner_dir) != {lease_id}:
            time.sleep(0.25)
        assert _open_pause_parks(runner_dir) == {lease_id}, (
            "the usage-limited lease was never re-parked after the crash — recovery abandoned "
            "the chunk instead of keeping the claim"
        )
        # The claim survived the crash: no closure at all.
        assert _closure_reason(runner_dir, lease_id) is None, (
            "recovery closed the usage-limited lease — the pause became a detach/failure"
        )
        # A usage-limit park, not a hub-side per-chunk pause — the hub still sees the chunk as
        # running, unlike the operator pause-park scenario's `"paused"`.
        assert hub.get(f"/api/chunks/{chunk_id}").json()["status"] == "running"
        runner_url = await_host(runner_dir, runner_proc)
        runner = runner_api(runner_dir, runner_url)
        view = runner.get("/api/runner").json()
        assert view["pause"]["local"] is False, "a usage limit engaged the runner's brake"
        assert _usage_limit_mark_count(runner_dir) == 1, "the recovered pass marked the limit a second time"
        _assert_invariants(
            runner_dir, hub_dir, when=f"after the usage-limit park recovered past {point}", after_recovery=True
        )

        # The limit named no reset, so the floor would hold for its fallback; a clear opens it now and
        # the SAME session finishes the work it was parked mid-way through.
        _clear_subscription_floor(runner_dir, runner_url)
        assert wait_status(hub, chunk_id, {"done"}) == "done", f"chunk did not converge after kill at {point}"

        after = leases_for_chunk(runner_dir, chunk_id)
        # Nothing worked twice: still exactly one lease, same lease/epoch/session — the park
        # cost the chunk a process, not an attempt.
        assert len(after) == 1, f"the usage-limit park/resume cycle minted an extra lease (retry, not resume): {after}"
        assert (after[0][0], after[0][1], after[0][2]) == (lease_id, epoch, session_id)
        _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)
        tree = git_bare(crash_env.origins / "toy-api.git", "log", "--oneline", "--", landed_file)
        commits = [line for line in tree.splitlines() if line.strip()]
        assert len(commits) == 1, f"{landed_file} landed {len(commits)} times on bare main:\n{tree}"
    finally:
        hub.close()
        if runner is not None:
            runner.close()
        terminate(runner_proc)
        terminate(hub_proc)


# --- Release of a gate-parked chunk — the release.* crash points ---

#: The utilization line the between-steps scenario's runner works under, and a reading on each side of it.
_RELEASE_LINE_PCT = 95.0
_UNDER_LINE_PCT = 40.0
_OVER_LINE_PCT = 96.0


_JUDGEMENT_SCRIPT_PASS = "verdict('pass', 'the mock harness committed the change; checks are green')\n"


def _wait_then_build_script(landed_file: str, go_marker: Path) -> str:
    """:func:`build_script`, held until ``go_marker`` exists — so a sample crossing the line lands while the step is
    in flight, and the gate declines the node after it, never this one."""
    return (
        f"import pathlib, time\nwhile not pathlib.Path({str(go_marker)!r}).exists():\n    time.sleep(0.2)\n"
    ) + build_script(landed_file)


def _usage_limited_once_build_script(landed_file: str, marker: Path) -> str:
    """Usage-limited on its first call, before touching the repo; :func:`build_script` on every later one — so the
    chunk a usage limit gave back is built from its step's start once it is claimed again."""
    first = (
        "import pathlib\n"
        f"_marker = pathlib.Path({str(marker)!r})\n"
        "if not _marker.exists():\n"
        "    _marker.write_text('limited once\\n')\n"
        "    usage_limited()\n"
        "else:\n"
    )
    return first + "".join(f"    {line}\n" for line in build_script(landed_file).splitlines())


def _release_graph_yaml(build_prompt: str, *, review: bool) -> str:
    """A ``build -> [review ->] deliver`` graph; ``review`` gives the step the gate declines a node to enter."""
    import yaml

    judged = {
        "prompt": _JUDGEMENT_SCRIPT_PASS,
        "choices": {"pass": {"description": "Committed and green.", "to": "review" if review else "deliver"}},
    }
    nodes: dict[str, object] = {
        "build": {
            "executor": "runner",
            "prompt": build_prompt,
            "judgement": judged,
            "retries": {"max": 1, "exhausted": "escalate"},
        }
    }
    if review:
        nodes["review"] = {
            "executor": "runner",
            "prompt": "print('reviewed')\n",
            "judgement": {
                "prompt": _JUDGEMENT_SCRIPT_PASS,
                "choices": {"pass": {"description": "Ready to land.", "to": "deliver"}},
            },
            "retries": {"max": 1, "exhausted": "escalate"},
        }
    nodes["deliver"] = land_node()
    return yaml.safe_dump({"name": "default-delivery", "entry": "build", "nodes": nodes}, sort_keys=False)


def _ingest_release_chunk(hub: httpx2.Client, forge: httpx2.Client, title: str, graph: str) -> str:
    minted = hub.post("/api/graphs", json={"definition_yaml": graph})
    assert minted.status_code == 201, minted.text
    issue = forge.post(f"/repos/{REPO}/issues", json={"title": title, "body": "a release crash chunk"})
    assert issue.status_code == 201, issue.text
    ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{issue.json()['number']}"]})
    assert ingested.status_code == 201, ingested.text
    chunk_id = ingested.json()["chunk_id"]
    assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    return chunk_id


def _utilization_sample(runner_dir: Path, utilization_pct: float) -> None:
    """A successful sample of the runner's subscription taken now, its one window at ``utilization_pct``."""
    config = load_runner_config(runner_dir)
    window = {
        "window": "five_hour",
        "utilization_pct": utilization_pct,
        "resets_at": (datetime.now(UTC) + timedelta(hours=3)).isoformat(),
        "window_seconds": 5 * 3600,
    }
    engine = create_engine_from_url(config.db_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                insert(runner_schema.external_usage_samples).values(
                    slug=config.subscriptions[0].slug,
                    sampled_at=datetime.now(UTC),
                    payload=json.dumps({"windows": [window]}),
                )
            )
    finally:
        engine.dispose()


def _holds_environments(runner_dir: Path, chunk_id: str) -> bool:
    store, engine = _runner_store(runner_dir)
    try:
        return chunk_id in store.live_tenure_chunk_ids()
    finally:
        engine.dispose()


def _spawn_usage_facts(runner_dir: Path, lease_id: str) -> int:
    with _audit_connection(runner_dir) as conn:
        rows = conn.execute(
            select(runner_schema.usage_facts.c.id)
            .where(runner_schema.usage_facts.c.lease_id == lease_id)
            .where(runner_schema.usage_facts.c.kind.in_(("spawn", "resume")))
        ).all()
    return len(rows)


@pytest.mark.parametrize("point", _RELEASE_SWEEP)
def test_kill9_at_release_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` after the hub took a gate-parked chunk back, before the runner let go of it, converges: no lease,
    park, or environment kept that the hub no longer routes here, and the chunk lands once, cold, when its gate reopens."""
    usage_limited = point.startswith("release.usage-limited")
    partial_release = point == "release.binding-after-release"
    paths: dict[str, Path] = {}
    landed_file = f"LANDED-{point.replace('.', '_')}.md"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"
    marker = tmp_path / "release-marker"

    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        if usage_limited:
            graph = _release_graph_yaml(_usage_limited_once_build_script(landed_file, marker), review=False)
            throttle = ThrottleSettings(on_usage_limit=HoldOrRelease.RELEASE)
        else:
            build = _wait_then_build_script(landed_file, marker)
            if partial_release:
                # The worker began in the original environment; disambiguate its
                # declaration once the fixture adds another binding to the lease.
                build = "import os\n" + build.replace(
                    '"--repo", repo, "--branch", _branch, "--commit", _commit',
                    '"--env", os.environ["BLIZZARD_ENV_IDS"].split(",")[0], '
                    '"--repo", repo, "--branch", _branch, "--commit", _commit',
                )
            graph = _release_graph_yaml(build, review=True)
            throttle = ThrottleSettings(
                utilization=UtilizationSettings(below_pct=_RELEASE_LINE_PCT), on_decline=HoldOrRelease.RELEASE
            )
        chunk_id = _ingest_release_chunk(hub, crash_env.forge, landed_file, graph)
        config = write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        with_runner(config, throttle=throttle)
        _utilization_sample(runner_dir, _UNDER_LINE_PCT)
        runner_proc = start_runner(runner_dir, crash_point=point)

        assert wait_status(hub, chunk_id, {"running"}) == "running"
        lease_id, _epoch, _session, _pid = _lease_for_chunk(runner_dir, chunk_id)
        if partial_release:
            # The basic provider advertises a one-environment claim limit, so seed a
            # second real basic allocation into the existing route while its worker
            # is held at the marker. Keep the runner running so it can finish any
            # transaction that holds SQLite's write lock during fixture setup.
            store, engine = _runner_store(runner_dir)
            try:
                bindings = store.bindings_for_chunk(chunk_id)
                assert len(bindings) == 1
                original = bindings[0]
                provider = BasicWorkspaceProvider(
                    str(crash_env.workspace),
                    repos=world_repos(crash_env.workspace),
                    max_environments=2,
                    git=env_git(),
                )
                second = provider.acquire(chunk_id, 1, [original.environment_id])[0]
                store.record_binding(
                    chunk_id=chunk_id,
                    environment_id=second.environment_id,
                    workdir=second.workdir,
                    bound_at=SystemClock().now(),
                    workspace_id=original.workspace_id,
                    project_id=original.project_id,
                )
            finally:
                engine.dispose()
            hub_engine = create_engine_from_url(load_hub_config(hub_dir).db_url)
            try:
                with hub_engine.begin() as conn:
                    tenant_id = conn.execute(select(hub_schema.tenants.c.tenant_id)).scalar_one()
                    route = conn.execute(
                        select(hub_schema.route_environments)
                        .where(hub_schema.route_environments.c.environment_id == original.environment_id)
                        .where(hub_schema.route_environments.c.tenant_id == tenant_id)
                    ).one()
                    conn.execute(
                        insert(hub_schema.route_environments).values(
                            route_id=route.route_id, tenant_id=route.tenant_id, environment_id=second.environment_id
                        )
                    )
            finally:
                hub_engine.dispose()
            store, engine = _runner_store(runner_dir)
            try:
                bindings = store.bindings_for_chunk(chunk_id)
            finally:
                engine.dispose()
            assert len(bindings) == 2
            paths = {b.environment_id: Path(b.workdir) for b in bindings}
            assert len(paths) == 2
            assert all(
                p.is_relative_to(crash_env.workspace) and (p / ".blizzard-active").exists() for p in paths.values()
            )
        if not usage_limited:
            # The line is crossed while the first step runs; that step finishes, and its next node is declined.
            _utilization_sample(runner_dir, _OVER_LINE_PCT)
            marker.write_text("go\n")

        code = wait_death(runner_proc)
        assert code == -9, f"armed runner at {point} exited {code}, not SIGKILL (-9); point never reached?"
        status = hub.get(f"/api/chunks/{chunk_id}").json()["status"]
        if point == "release.binding-intent.before-hub":
            assert status == "running"
        else:
            assert status == "ready", "the hub never took the chunk back"
        if point != "release.binding-after-release":
            assert _holds_environments(runner_dir, chunk_id), "the environments were let go before the crash point"
        else:
            with _audit_connection(runner_dir) as conn:
                released = set(
                    conn.execute(
                        select(runner_schema.binding_releases.c.environment_id).where(
                            runner_schema.binding_releases.c.chunk_id == chunk_id
                        )
                    ).scalars()
                )
                intent = conn.execute(
                    select(runner_schema.binding_release_intents).where(
                        runner_schema.binding_release_intents.c.chunk_id == chunk_id
                    )
                ).one()
                completions = conn.execute(
                    select(runner_schema.binding_release_completions).where(
                        runner_schema.binding_release_completions.c.chunk_id == chunk_id
                    )
                ).all()
            assert set(json.loads(intent.environment_ids)) == set(paths)
            assert len(released) == 1 and released < set(paths)
            assert not completions
            assert all((p / ".blizzard-active").exists() == (env_id not in released) for env_id, p in paths.items())
            assert _holds_environments(runner_dir, chunk_id), "the second binding did not survive the kill"
        _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)

        # Restart UNARMED, the gate still declining: a usage-limited lease is abandoned at once, and an interrupted
        # claim's binding is held unclaimed until the gate admits again; either way the chunk stays ready.
        runner_proc = start_runner(runner_dir, crash_point=None)
        runner_url = await_host(runner_dir, runner_proc)
        if usage_limited:
            assert wait_for_closure(runner_dir, lease_id) == "released"
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline and _holds_environments(runner_dir, chunk_id):
                time.sleep(0.25)
            assert not _holds_environments(runner_dir, chunk_id), f"recovery past {point} kept the environments"
            assert _spawn_usage_facts(runner_dir, lease_id) == 1, "the half-done step's usage was not booked once"
        else:
            time.sleep(5.0)
            assert _closure_reason(runner_dir, lease_id) is not None, "the finished step's lease never closed"
        if partial_release:
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline and _holds_environments(runner_dir, chunk_id):
                time.sleep(0.25)
            assert not _holds_environments(runner_dir, chunk_id), "recovery left the second binding held"
            assert all(not (p / ".blizzard-active").exists() for p in paths.values())
            with _audit_connection(runner_dir) as conn:
                released = set(
                    conn.execute(
                        select(runner_schema.binding_releases.c.environment_id).where(
                            runner_schema.binding_releases.c.chunk_id == chunk_id
                        )
                    ).scalars()
                )
                completions = conn.execute(
                    select(runner_schema.binding_release_completions).where(
                        runner_schema.binding_release_completions.c.chunk_id == chunk_id
                    )
                ).all()
            assert released == set(paths)
            assert len(completions) == 1
        assert _open_pause_parks(runner_dir) == set(), "a park outlived the release"
        assert hub.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready", "the declining runner claimed it back"
        assert len(leases_for_chunk(runner_dir, chunk_id)) == 1, "a node was entered while the gate declined"
        _assert_invariants(runner_dir, hub_dir, when=f"after recovery past {point}", after_recovery=True)

        # The gate reopens: the chunk is claimed cold and lands once.
        if usage_limited:
            _clear_subscription_floor(runner_dir, runner_url)
        else:
            _utilization_sample(runner_dir, _UNDER_LINE_PCT)
        assert wait_status(hub, chunk_id, {"done"}) == "done", f"chunk did not converge after kill at {point}"
        # Two leases and no more: the abandoned build and its cold re-entry, or one per runner node.
        assert len(leases_for_chunk(runner_dir, chunk_id)) == 2
        _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)
        tree = git_bare(crash_env.origins / "toy-api.git", "log", "--oneline", "--", landed_file)
        commits = [line for line in tree.splitlines() if line.strip()]
        assert len(commits) == 1, f"{landed_file} landed {len(commits)} times on bare main:\n{tree}"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


def _open_turns(hub_dir: Path) -> int:
    """The number of hub turns with no end, read straight off the hub store — a turn left open after convergence
    is a turn no task answers for."""
    engine = create_engine_from_url(load_hub_config(hub_dir).db_url)
    try:
        with engine.connect() as conn:
            turns = hub_schema.hub_turns
            rows = conn.execute(hub_scoped(select(turns.c.turn_id).where(turns.c.ended_at.is_(None)))).all()
        return len(rows)
    finally:
        engine.dispose()


# --- Hub turns — the flow.* windows of the flow driver and a pending node's turns ---


def _pending_graph_yaml(landed_file: str) -> str:
    """A ``build -> deliver(action) -> done`` graph whose ``deliver`` takes ``test.sequence``, answering the
    reserved ``pending`` on its first pass and ``done`` on every later one — a brisk ``poll_interval`` and generous
    ``poll_timeout`` keep this scenario on the resume path rather than the timeout kick-back."""
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": build_script(landed_file),
                "judgement": {
                    "prompt": "verdict('pass', 'the mock harness committed the change; checks are green')\n",
                    "choices": {"pass": {"description": "Committed and green.", "to": "deliver"}},
                },
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "deliver": {
                "executor": "hub",
                "action": "test.sequence",
                "with": {"choices": ["pending", "done"]},
                "poll_interval": 1,
                "poll_timeout": 600,
                "judgement": {
                    "choices": {
                        "done": {"description": "Delivered; finish.", "to": "done"},
                        "failure": {"description": "The pass failed; back to build.", "to": "build"},
                    },
                },
            },
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


def _ingest_pending_chunk(hub: httpx2.Client, forge: httpx2.Client, landed_file: str) -> str:
    """Mint the pending-then-done graph, file a fresh issue, and ingest it to a ready chunk."""
    minted = hub.post("/api/graphs", json={"definition_yaml": _pending_graph_yaml(landed_file)})
    assert minted.status_code == 201, minted.text
    issue = forge.post(f"/repos/{REPO}/issues", json={"title": landed_file, "body": "a pending-poll crash-sweep chunk"})
    assert issue.status_code == 201, issue.text
    number = issue.json()["number"]
    ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{number}"]})
    assert ingested.status_code == 201, ingested.text
    chunk_id = ingested.json()["chunk_id"]
    assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    assert hub.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready"
    return chunk_id


#: The point a boot-recovery kill first leaves a turn open at, so the armed boot has a turn to end.
_OPEN_TURN_POINT = "flow.after-turn-start.before-pass"


@pytest.mark.parametrize("point", _FLOW_SWEEP)
def test_kill9_at_flow_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` in a flow driver window — or in boot recovery, after a kill left a turn open — converges on
    restart: the open turn ends, the visit is submitted again, its turns poll on from the durable facts, no turn is
    left open, and the two passes the node needs are each taken exactly once."""
    landed_file = f"LANDED-{point.replace('.', '_')}.md"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"
    boot = point == "flow.boot.after-interrupt"

    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=_OPEN_TURN_POINT if boot else point)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        chunk_id = _ingest_pending_chunk(hub, crash_env.forge, landed_file)
        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=None)

        code = wait_death(hub_proc)
        assert code == -9, f"armed hub at {point} exited {code}, not SIGKILL (-9); point never reached?"
        _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)
        if boot:
            assert _open_turns(hub_dir) == 1, "the first kill must leave a turn open for boot to end"
            hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=point)
            code = wait_death(hub_proc)
            assert code == -9, f"armed hub at {point} exited {code}, not SIGKILL (-9); point never reached?"
            _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)

        hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
        await_http(hub, "/api/health", proc=hub_proc)
        status = wait_status(hub, chunk_id, {"done", "stopped", "needs_human"})
        assert status == "done", f"chunk did not converge to done after kill at {point} (last {status!r})"
        _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)
        assert _open_turns(hub_dir) == 0, f"a hub turn was left open after convergence past {point}"

        # One pass answered `pending` and one `done`: a re-taken pass counted past every durable marker.
        names = [a["name"] for a in hub.get(f"/api/chunks/{chunk_id}").json()["artifacts"]]
        recorded = sorted(n for n in names if n.startswith("test-sequence/"))
        assert recorded == ["test-sequence/0", "test-sequence/1"], f"the re-poll must count past it: {recorded}"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


# --- A two-repository delivery — the fixtures a two-repo ``land`` builds on ---

_WEB_REPO_NAME = "toy-web"


def _two_repo_build_script(landed_file: str) -> str:
    """A build node that commits ``landed_file`` in BOTH fixture repos' worktrees, then
    pushes and declares each through the real `blizzard runner artifact commit` verb.
    So the chunk submits a ``git_commit`` pointer for ``toy-api`` AND
    ``toy-web`` — a genuine 2-repo land for the deliver script to loop over."""
    return (
        "import subprocess, pathlib\n"
        f"for repo in [{REPO_NAME!r}, {_WEB_REPO_NAME!r}]:\n"
        # The basic provider's worktrees arrive detached; the worker owns its branch.
        f'    subprocess.run(["git", "-C", repo, "switch", "-C", {BUILD_BRANCH!r}], check=True)\n'
        f"    (pathlib.Path(repo) / {landed_file!r}).write_text('landed by the mid-script sweep\\n')\n"
        '    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)\n'
        "    subprocess.run(\n"
        '        ["git", "-C", repo,\n'
        '         "-c", "user.email=mock@blizzard.local", "-c", "user.name=Mock Harness",\n'
        '         "commit", "-m", "feat: land a change in " + repo],\n'
        "        check=True,\n"
        "    )\n"
        "    _branch = subprocess.run(\n"
        '        ["git", "-C", repo, "rev-parse", "--abbrev-ref", "HEAD"],\n'
        "        check=True, capture_output=True, text=True,\n"
        "    ).stdout.strip()\n"
        "    _commit = subprocess.run(\n"
        '        ["git", "-C", repo, "rev-parse", "HEAD"],\n'
        "        check=True, capture_output=True, text=True,\n"
        "    ).stdout.strip()\n"
        '    subprocess.run(["git", "-C", repo, "push", "--force-with-lease", "origin", _branch], check=True)\n'
        "    subprocess.run(\n"
        '        ["blizzard", "runner", "artifact", "commit",\n'
        '         "--repo", repo, "--branch", _branch, "--commit", _commit],\n'
        "        check=True,\n"
        "    )\n"
    )


def _merged_markers(hub: httpx2.Client, chunk_id: str) -> list[str]:
    """The chunk's durable ``merged/<repo>`` marker artifact names, read through the hub API."""
    detail = hub.get(f"/api/chunks/{chunk_id}")
    detail.raise_for_status()
    return sorted(a["name"] for a in detail.json()["artifacts"] if a["name"].startswith("merged/"))


def _create_web_repository(hub: httpx2.Client, forge_url: str) -> None:
    """The second repository the two-repo land resolves its ``toy-web`` commit against."""
    repository = fixture_repository(_WEB_REPO_NAME, ensure_fixture_forge(hub, forge_url), owner=OWNER)
    repository["allow_no_ci"] = True  # The fixture forge has no CI.
    create_repositories(hub, [repository])


def _repo_pull_count(forge: httpx2.Client, repo: str) -> int:
    resp = forge.get(f"/repos/{OWNER}/{repo}/pulls", params={"state": "all"})
    resp.raise_for_status()
    return len(resp.json())


# --- Hub action pass — the action.* effect-write windows ---


def _action_graph_yaml(landed_file: str) -> str:
    """A ``build -> deliver(action) -> done`` graph whose ``deliver`` takes ``test.sequence``: each pass records
    a ``test-sequence/<n>`` marker through the effect sink, then answers ``done``."""
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": build_script(landed_file),
                "judgement": {
                    "prompt": "verdict('pass', 'the mock harness committed the change; checks are green')\n",
                    "choices": {"pass": {"description": "Committed and green.", "to": "deliver"}},
                },
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "deliver": {
                "executor": "hub",
                "action": "test.sequence",
                "with": {"choices": ["done"]},
                "judgement": {
                    "choices": {
                        "done": {"description": "Delivered; finish.", "to": "done"},
                        "failure": {"description": "The pass failed; back to build.", "to": "build"},
                    },
                },
            },
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


@pytest.mark.parametrize("point", _ACTION_SWEEP)
def test_kill9_at_action_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` while a pass's effect is written recovers: a crash before the effect is durable re-takes
    the pass and writes it once, a crash after it finds it durable and the next pass counts past it, and no
    turn is left open."""
    landed_file = f"LANDED-{point.replace('.', '_')}.md"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"

    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=point)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        minted = hub.post("/api/graphs", json={"definition_yaml": _action_graph_yaml(landed_file)})
        assert minted.status_code == 201, minted.text
        issue = crash_env.forge.post(f"/repos/{REPO}/issues", json={"title": landed_file, "body": "an action sweep"})
        assert issue.status_code == 201, issue.text
        ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{issue.json()['number']}"]})
        assert ingested.status_code == 201, ingested.text
        chunk_id = ingested.json()["chunk_id"]
        assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=None)

        code = wait_death(hub_proc)
        assert code == -9, f"armed hub at {point} exited {code}, not SIGKILL (-9); point never reached?"
        _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)

        # Restart unarmed: boot ends the open turn and the flow driver takes the hub node's next turn.
        hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
        await_http(hub, "/api/health", proc=hub_proc)
        status = wait_status(hub, chunk_id, {"done", "stopped", "needs_human"})
        assert status == "done", f"chunk did not converge to done after kill at {point} (last {status!r})"
        _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)
        assert _open_turns(hub_dir) == 0, f"a hub turn was left open after convergence past {point}"

        names = [a["name"] for a in hub.get(f"/api/chunks/{chunk_id}").json()["artifacts"]]
        recorded = sorted(n for n in names if n.startswith("test-sequence/"))
        if point == "action.after-effect.before-write":
            assert recorded == ["test-sequence/0"], (
                f"the unwritten effect must be written once on the re-take: {recorded}"
            )
        elif point == "action.after-write.before-resume":
            assert recorded == ["test-sequence/0", "test-sequence/1"], f"the re-take must count past it: {recorded}"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


# --- A two-repository ``land`` — the action.* windows, and the window between its repositories ---

# The first landing record's own write: durable beside its close intents, before the pass resumes into the
# second repository's merge — the window between the two repositories.
_BETWEEN_REPOSITORIES_POINT = "close.after-enqueue.before-drain"


def _land_graph_two_repo_yaml(landed_file: str) -> str:
    """A ``build -> deliver`` graph whose ``deliver`` takes the shipped ``land`` action over both fixture
    repositories against the mock forge, with every answer routed and a brisk poll cadence."""
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": _two_repo_build_script(landed_file),
                "judgement": {
                    "prompt": "verdict('pass', 'committed the change in both repos; checks are green')\n",
                    "choices": {"pass": {"description": "Committed and green.", "to": "deliver"}},
                },
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "deliver": {
                "executor": "hub",
                "action": "land",
                "poll_interval": 1,
                "poll_timeout": 90,
                "judgement": {
                    "choices": {
                        "landed": {"description": "Every repo's PR merged cleanly.", "to": "done"},
                        "conflict": {"description": "A repo's PR read dirty; back to build.", "to": "build"},
                        "failure": {"description": "A repo could not land; back to build.", "to": "build"},
                        "inherited-failure": {
                            "description": "Every remaining check failure is inherited from the base; back to build.",
                            "to": "build",
                        },
                    }
                },
            },
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


def _landed_repos(hub_dir: Path, chunk_id: str) -> list[str]:
    """The repositories a chunk's landing records name, read straight off the hub store while the hub is down."""
    engine = create_engine_from_url(load_hub_config(hub_dir).db_url)
    try:
        with engine.connect() as conn:
            landed = hub_schema.delivery_repo_landed
            rows = conn.execute(hub_scoped(select(landed.c.repo).where(landed.c.chunk_id == chunk_id))).all()
        return sorted(row.repo for row in rows)
    finally:
        engine.dispose()


def _kill_two_repo_land(crash_env: CrashEnv, tmp_path: Path, point: str, *, merged_at_kill: int) -> None:
    """Drive a two-repository ``land`` into ``point``, assert ``merged_at_kill`` landings were durable when the hub
    died, restart it unarmed, and assert each repository landed exactly once through exactly one PR."""
    landed_file = f"LANDED-{point.replace('.', '_')}.md"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"
    api_bare = crash_env.origins / f"{REPO_NAME}.git"
    web_bare = crash_env.origins / f"{_WEB_REPO_NAME}.git"

    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=point)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        _create_web_repository(hub, crash_env.forge_url)
        api_pulls_before = _repo_pull_count(crash_env.forge, REPO_NAME)
        web_pulls_before = _repo_pull_count(crash_env.forge, _WEB_REPO_NAME)

        minted = hub.post("/api/graphs", json={"definition_yaml": _land_graph_two_repo_yaml(landed_file)})
        assert minted.status_code == 201, minted.text
        issue = crash_env.forge.post(f"/repos/{REPO}/issues", json={"title": landed_file, "body": "a land sweep"})
        assert issue.status_code == 201, issue.text
        ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{issue.json()['number']}"]})
        assert ingested.status_code == 201, ingested.text
        chunk_id = ingested.json()["chunk_id"]
        assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=None)

        code = wait_death(hub_proc)
        assert code == -9, f"armed hub at {point} exited {code}, not SIGKILL (-9); point never reached?"
        _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)
        landed_at_kill = _landed_repos(hub_dir, chunk_id)
        assert len(landed_at_kill) == merged_at_kill, f"{point}: {landed_at_kill} were durable at the kill"

        # Restart unarmed: boot ends the open turn and the flow driver takes the hub node's next turn.
        hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
        await_http(hub, "/api/health", proc=hub_proc)
        status = wait_status(hub, chunk_id, {"done", "stopped", "needs_human"}, timeout=120.0)
        assert status == "done", f"chunk did not converge to done after kill at {point} (last {status!r})"
        _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)
        assert _open_turns(hub_dir) == 0, f"a hub turn was left open after convergence past {point}"

        assert _merged_markers(hub, chunk_id) == sorted(
            [f"merged/{OWNER}/{REPO_NAME}", f"merged/{OWNER}/{_WEB_REPO_NAME}"]
        )
        for bare in (api_bare, web_bare):
            tree = git_bare(bare, "log", "--oneline", "--", landed_file)
            landings = [ln for ln in tree.splitlines() if ln.strip()]
            assert len(landings) == 1, f"{landed_file} landed {len(landings)}x on {bare.name}:\n{tree}"
        assert _repo_pull_count(crash_env.forge, REPO_NAME) - api_pulls_before == 1, "toy-api opened != 1 PR"
        assert _repo_pull_count(crash_env.forge, _WEB_REPO_NAME) - web_pulls_before == 1, "toy-web opened != 1 PR"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


@pytest.mark.parametrize("point", _ACTION_SWEEP)
def test_kill9_at_action_crash_point_through_land(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` at a ``land`` pass's first effect write — the first repository's PR identity, before any
    merge — re-takes the pass on restart against the same PRs, and each repository lands exactly once."""
    _kill_two_repo_land(crash_env, tmp_path, point, merged_at_kill=0)


def test_kill9_between_land_repositories(crash_env: CrashEnv, tmp_path: Path) -> None:
    """A two-repository ``land`` killed between its repositories — the first landing record durable, the second
    repository not yet merged — lands the second on restart without merging the first twice."""
    _kill_two_repo_land(crash_env, tmp_path, _BETWEEN_REPOSITORIES_POINT, merged_at_kill=1)


@pytest.mark.parametrize("point", _POLICY_SWEEP)
def test_kill9_at_policy_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """Recover each policy boundary without duplicating a landing or a parked PR."""
    import yaml

    park = point in {"policy.after-open-change.before-marker", "policy.after-merged-read.before-marker"}
    landed_file = f"POLICY-{point.replace('.', '_')}.md"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"
    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=point)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        configured = hub.patch(
            f"/api/repositories/{REPO_NAME}", json={"landing_policy": "park" if park else "fast-forward"}
        )
        assert configured.status_code == 200, configured.text
        pulls_before = _repo_pull_count(crash_env.forge, REPO_NAME)
        graph = yaml.safe_load(landing_graph_yaml(landed_file, (REPO_NAME,), poll_interval=1, record_findings=False))
        if not park:
            # Move main after the worker's commit so candidate creation is unavoidable.
            graph["nodes"]["build"]["prompt"] += (
                f"path = str(root / {REPO_NAME!r})\n"
                "subprocess.run(['git', '-C', path, 'fetch', 'origin', 'main'], check=True)\n"
                "subprocess.run(['git', '-C', path, 'switch', '-C', 'base-update', 'origin/main'], check=True)\n"
                f"(pathlib.Path(path) / {('BASE-' + landed_file)!r}).write_text('base moved\\n')\n"
                "subprocess.run(['git', '-C', path, 'add', '-A'], check=True)\n"
                "subprocess.run(['git', '-C', path, '-c', 'user.email=mock@blizzard.local', "
                "'-c', 'user.name=Mock Harness', 'commit', '-m', 'base update'], check=True)\n"
                "subprocess.run(['git', '-C', path, 'push', 'origin', 'HEAD:main'], check=True)\n"
            )
        minted = hub.post("/api/graphs", json={"definition_yaml": yaml.safe_dump(graph, sort_keys=False)})
        assert minted.status_code == 201, minted.text
        issue = crash_env.forge.post(f"/repos/{REPO}/issues", json={"title": landed_file, "body": "policy sweep"})
        assert issue.status_code == 201, issue.text
        ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{issue.json()['number']}"]})
        assert ingested.status_code == 201, ingested.text
        chunk_id = ingested.json()["chunk_id"]
        assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=None)

        def merge_open_pr() -> None:
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                pulls = crash_env.forge.get(f"/repos/{REPO}/pulls", params={"state": "open"})
                assert pulls.status_code == 200, pulls.text
                matching = [p for p in pulls.json() if p["title"].find(landed_file) >= 0]
                if matching:
                    merged = crash_env.forge.put(f"/repos/{REPO}/pulls/{matching[0]['number']}/merge", json={})
                    assert merged.status_code == 200, merged.text
                    return
                time.sleep(0.5)
            pytest.fail(f"parked PR not opened for {point}")

        if point == "policy.after-merged-read.before-marker":
            merge_open_pr()
        code = wait_death(hub_proc, timeout=180.0)
        assert code == -9, f"armed hub at {point} exited {code}, not SIGKILL (-9); point never reached?"
        _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)
        hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
        await_http(hub, "/api/health", proc=hub_proc)
        if point == "policy.after-open-change.before-marker":
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                detail = hub.get(f"/api/chunks/{chunk_id}")
                pending: dict[str, object] = detail.json().get("pending") or {}
                if detail.status_code == 200 and pending.get("kind") == "awaiting-merge":
                    break
                time.sleep(0.25)
            else:
                pytest.fail("recovery did not record the parked PR")
            merge_open_pr()
        status = wait_status(hub, chunk_id, {"done", "stopped", "needs_human"}, timeout=180.0)
        assert status == "done", f"chunk did not converge after {point}: {status}"
        _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)
        assert _open_turns(hub_dir) == 0
        assert _landed_repos(hub_dir, chunk_id) == [REPO]
        assert _merged_markers(hub, chunk_id) == [f"merged/{OWNER}/{REPO_NAME}"]
        tree = git_bare(crash_env.origins / f"{REPO_NAME}.git", "log", "--oneline", "--", landed_file)
        assert len(tree.splitlines()) == 1, tree
        assert _repo_pull_count(crash_env.forge, REPO_NAME) - pulls_before == int(park)
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


@pytest.mark.parametrize("point", _REBASE_SWEEP)
def test_kill9_at_rebase_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """Lose the update response after the forge rewrites the head; recover and land once."""
    import yaml

    landed_file = f"REBASE-{point.replace('.', '_')}.md"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"
    origin = crash_env.origins / f"{REPO_NAME}.git"
    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=point)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    # The mock reports a mergeable diverged branch as clean unless told that
    # the repository requires an up-to-date head.
    levers = ("merge_commits_disallowed", "squash_merge_disallowed", "stale_branch")
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        for lever in levers:
            response = crash_env.forge.post(f"/_levers/{lever}", json={"repo": REPO})
            assert response.status_code == 200, response.text
        pulls_before = _repo_pull_count(crash_env.forge, REPO_NAME)
        graph = yaml.safe_load(landing_graph_yaml(landed_file, (REPO_NAME,), poll_interval=1, record_findings=False))
        # The worker's declared work is on the old base. Advance main with an independent
        # commit before delivery, so the adapter must perform a rebase update.
        graph["nodes"]["build"]["prompt"] += (
            f"path = str(root / {REPO_NAME!r})\n"
            "subprocess.run(['git', '-C', path, 'fetch', 'origin', 'main'], check=True)\n"
            "subprocess.run(['git', '-C', path, 'switch', '-C', 'base-update', 'origin/main'], check=True)\n"
            f"(pathlib.Path(path) / {('BASE-' + landed_file)!r}).write_text('base moved\\n')\n"
            "subprocess.run(['git', '-C', path, 'add', '-A'], check=True)\n"
            "subprocess.run(['git', '-C', path, '-c', 'user.email=mock@blizzard.local', "
            "'-c', 'user.name=Mock Harness', 'commit', '-m', 'base update'], check=True)\n"
            "subprocess.run(['git', '-C', path, 'push', 'origin', 'HEAD:main'], check=True)\n"
        )
        minted = hub.post("/api/graphs", json={"definition_yaml": yaml.safe_dump(graph, sort_keys=False)})
        assert minted.status_code == 201, minted.text
        issue = crash_env.forge.post(f"/repos/{REPO}/issues", json={"title": landed_file, "body": "rebase sweep"})
        assert issue.status_code == 201, issue.text
        ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{issue.json()['number']}"]})
        assert ingested.status_code == 201, ingested.text
        chunk_id = ingested.json()["chunk_id"]
        assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=None)
        code = wait_death(hub_proc, timeout=180.0)
        assert code == -9, f"armed hub at {point} exited {code}, not SIGKILL (-9); point never reached?"
        _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)
        pulls = crash_env.forge.get(f"/repos/{REPO}/pulls", params={"state": "open"})
        assert pulls.status_code == 200, pulls.text
        matching = [p for p in pulls.json() if landed_file in p["title"]]
        assert len(matching) == 1, matching
        head = matching[0]["head"]["sha"]
        base = git_bare(origin, "rev-parse", "main")
        assert git_bare(origin, "rev-parse", f"{head}^") == base
        assert _landed_repos(hub_dir, chunk_id) == []

        hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
        await_http(hub, "/api/health", proc=hub_proc)
        status = wait_status(hub, chunk_id, {"done", "stopped", "needs_human"}, timeout=180.0)
        assert status == "done", f"chunk did not converge after {point}: {status}"
        _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)
        assert _open_turns(hub_dir) == 0
        assert _landed_repos(hub_dir, chunk_id) == [REPO]
        assert _merged_markers(hub, chunk_id) == [f"merged/{REPO}"]
        tree = git_bare(origin, "log", "--oneline", "--", landed_file)
        assert len(tree.splitlines()) == 1, tree
        assert _repo_pull_count(crash_env.forge, REPO_NAME) - pulls_before == 1
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)
        for lever in levers:
            crash_env.forge.delete(f"/_levers/{lever}", params={"repo": REPO})


# --- Operator chunk restart (#370) — the preempt kill→closure crash point ---


def _preempt_build_script(landed_file: str, marker: Path) -> str:
    """A build node that ``hang()``s the FIRST time it runs and does the real work the
    second, so the preempted attempt is genuinely in-flight and the re-entry it forces
    converges. The marker is written before the hang: a fresh session past the restart
    finds it and falls straight through to :func:`build_script`'s commit/push/declare."""
    return (
        "import pathlib\n"
        f"marker = pathlib.Path({str(marker)!r})\n"
        "if not marker.exists():\n"
        "    marker.write_text('hung once\\n')\n"
        "    hang()\n"
    ) + build_script(landed_file)


def _preempt_graph_yaml(landed_file: str, marker: Path) -> str:
    """The hang-first ``build -> deliver`` graph this scenario restarts mid-flight."""
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": _preempt_build_script(landed_file, marker),
                "judgement": {
                    "prompt": "verdict('pass', 'committed after the restart; checks are green')\n",
                    "choices": {
                        "pass": {
                            "description": "The change is committed and the node's checks are green.",
                            "to": "deliver",
                        }
                    },
                },
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "deliver": land_node(),
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


def _ingest_preempt_chunk(hub: httpx2.Client, forge: httpx2.Client, landed_file: str, marker: Path) -> str:
    """Mint the hang-first graph and ingest a fresh issue against it to a ready chunk."""
    minted = hub.post("/api/graphs", json={"definition_yaml": _preempt_graph_yaml(landed_file, marker)})
    assert minted.status_code == 201, minted.text
    issue = forge.post(f"/repos/{REPO}/issues", json={"title": landed_file, "body": "a preempt-crash chunk"})
    assert issue.status_code == 201, issue.text
    number = issue.json()["number"]
    ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{number}"]})
    assert ingested.status_code == 201, ingested.text
    chunk_id = ingested.json()["chunk_id"]
    assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202  # rests not-ready otherwise
    return chunk_id


@pytest.mark.parametrize("point", _PREEMPT_SWEEP)
def test_kill9_at_preempt_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` between a restarted chunk's worker kill and its ``preempted`` closure
    still costs the node no retry (#370): the hub's fence is durable, so recovery preempts
    again rather than reaping or failing the attempt, and the chunk lands exactly once."""
    landed_file = f"LANDED-{point.replace('.', '_')}.md"
    marker = tmp_path / "hang-first.marker"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"

    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        chunk_id = _ingest_preempt_chunk(hub, crash_env.forge, landed_file, marker)
        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        # Armed from the start: unarmed in effect until a live PULL discovers the restart's
        # fence and reaches `point` inside the preempt it triggers.
        runner_proc = start_runner(runner_dir, crash_point=point)

        assert wait_status(hub, chunk_id, {"running"}) == "running"
        await_marker(marker)  # the worker is provably inside its hang, not racing the spawn
        before = leases_for_chunk(runner_dir, chunk_id)
        assert len(before) == 1, f"expected one lease before the restart, got {before}"
        lease_id, _epoch, session_id, pid_before = before[0]
        assert session_id and pid_before is not None

        # The operator restarts the running chunk — a claim-keeping move, not a detach.
        restarted = hub.post(f"/api/chunks/{chunk_id}/restart", json={"by": "crash-sweep"})
        assert restarted.status_code == 202, restarted.text

        # The armed runner's next PULL kills the hung worker and self-SIGKILLs before the closure.
        code = wait_death(runner_proc)
        assert code == -9, f"armed runner at {point} exited {code}, not SIGKILL (-9); point never reached?"
        _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)
        assert _closure_reason(runner_dir, lease_id) is None, "the closure was durable — the point fired too late"
        assert _session_ends(runner_dir) == set(), "a SIGKILL'd worker must record no session-end"

        # Restart UNARMED: the fence still stands at the hub, so recovery must reach the same
        # preempt — never a reap or a failure, either of which would spend the node's budget.
        runner_proc = start_runner(runner_dir, crash_point=None)
        reason = wait_for_closure(runner_dir, lease_id)
        assert reason == "preempted", (
            f"the restarted chunk's lease closed {reason!r}, not 'preempted' — recovery spent a "
            "retry on an attempt the operator superseded (issue #370's budget promise regressed?)"
        )
        assert _wait_for_cleared_resume_intents(runner_dir) == set(), "the resume-intent was not cleared after recovery"

        # The claim was kept throughout: the same runner re-enters and finishes the work.
        assert wait_status(hub, chunk_id, {"done"}) == "done", f"chunk did not converge after kill at {point}"
        after = leases_for_chunk(runner_dir, chunk_id)
        reasons = sorted(filter(None, (_closure_reason(runner_dir, row[0]) for row in after)))
        assert reasons == ["preempted", "transitioned"], f"unexpected closure set after the restart: {reasons}"

        _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)
        tree = git_bare(crash_env.origins / "toy-api.git", "log", "--oneline", "--", landed_file)
        commits = [line for line in tree.splitlines() if line.strip()]
        assert len(commits) == 1, f"{landed_file} landed {len(commits)} times on bare main:\n{tree}"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


# --- The escalating close — a worker that always fails, its retries exhausted by the first failure ---


def _always_fails_graph_yaml() -> str:
    """A ``build -> deliver`` graph whose build does nothing and whose judgement names no
    verdict, so every attempt fails — and ``retries.max: 0`` escalates on the first."""
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": "pass\n",
                "judgement": {
                    "prompt": "pass\n",  # no verdict: a failed attempt
                    "choices": {"pass": {"description": "The change is committed.", "to": "deliver"}},
                },
                "retries": {"max": 0, "exhausted": "escalate"},
            },
            "deliver": land_node(),
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


def _ingest_graph_chunk(hub: httpx2.Client, forge: httpx2.Client, title: str, graph: str) -> str:
    """Mint ``graph`` and ingest a fresh issue against it to a ready chunk."""
    minted = hub.post("/api/graphs", json={"definition_yaml": graph})
    assert minted.status_code == 201, minted.text
    issue = forge.post(f"/repos/{REPO}/issues", json={"title": title, "body": "a crash-sweep chunk"})
    assert issue.status_code == 201, issue.text
    number = issue.json()["number"]
    ingested = hub.post("/api/chunks", json={"tokens": [f"{REPO_NAME}:{number}"]})
    assert ingested.status_code == 201, ingested.text
    chunk_id = ingested.json()["chunk_id"]
    assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202  # rests not-ready otherwise
    return chunk_id


def _hub_escalations(hub_dir: Path, chunk_id: str) -> list[tuple[int, str | None]]:
    """Every hub escalation row for ``chunk_id``: (epoch, cause)."""
    engine = create_engine_from_url(load_hub_config(hub_dir).db_url)
    try:
        with engine.connect() as conn:
            table = hub_schema.escalations
            rows = conn.execute(
                hub_scoped(select(table.c.epoch, table.c.cause).where(table.c.chunk_id == chunk_id))
            ).all()
        return [(int(r[0]), r[1]) for r in rows]
    finally:
        engine.dispose()


def _wait_hub_escalations(hub_dir: Path, chunk_id: str, *, timeout: float = 30.0) -> list[tuple[int, str | None]]:
    deadline = time.monotonic() + timeout
    rows = _hub_escalations(hub_dir, chunk_id)
    while not rows and time.monotonic() < deadline:
        time.sleep(0.2)
        rows = _hub_escalations(hub_dir, chunk_id)
    return rows


@pytest.mark.parametrize("point", _ESCALATE_SWEEP)
def test_kill9_at_escalate_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` on either side of the escalating close still escalates exactly once:
    the closure and its ``escalation.recorded`` fact are one transaction, so recovery reads
    either an open lease it re-escalates or a durable escalation it delivers."""
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"

    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        chunk_id = _ingest_graph_chunk(hub, crash_env.forge, f"escalate {point}", _always_fails_graph_yaml())
        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=point)

        code = wait_death(runner_proc)
        assert code == -9, f"armed runner at {point} exited {code}, not SIGKILL (-9); point never reached?"
        _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)

        runner_proc = start_runner(runner_dir, crash_point=None)
        await_host(runner_dir, runner_proc)  # keeps the restart's own startup out of the convergence budget
        status = wait_status(hub, chunk_id, {"done", "stopped", "needs_human"})
        assert status == "needs_human", (
            f"chunk did not escalate after kill at {point} (last {status!r}, runner exit {runner_proc.poll()}):\n"
            f"{read_daemon_log(runner_dir / 'daemon.log')[-20_000:]}"
        )

        leases = leases_for_chunk(runner_dir, chunk_id)
        assert len(leases) == 1, f"retries are exhausted by the first failure, yet the chunk minted {leases}"
        lease_id, epoch, _session, _pid = leases[0]
        rows = _wait_hub_escalations(hub_dir, chunk_id)
        assert rows == [(epoch, "retries-exhausted")], f"expected one escalation for the lease, got {rows}"
        store, engine = _runner_store(runner_dir)
        try:
            escalation = store.open_escalation_for_chunk(chunk_id)
        finally:
            engine.dispose()
        assert escalation is not None and escalation.lease_id == lease_id
        _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


# --- The answer wake — a worker that asks, answered through the hub ---


def _asking_graph_yaml(landed_file: str, marker: Path) -> str:
    """A ``build -> deliver`` graph whose build asks until the test writes ``marker``, then
    builds. The answer is the build program itself, so the answer-woken session commits; a
    later re-entry of ``build`` finds the marker and builds without asking again."""
    import yaml

    prompt = (
        "import pathlib as _pathlib\n"
        f"if not _pathlib.Path({str(marker)!r}).exists():\n"
        "    ask('Which API style should the endpoint use?', ['rest', 'graphql'])\n"
    ) + build_script(landed_file)
    graph = {
        "name": "default-delivery",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": prompt,
                "judgement": {
                    "prompt": "verdict('pass', 'committed; checks are green')\n",
                    "choices": {"pass": {"description": "The change is committed.", "to": "deliver"}},
                },
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "deliver": land_node(),
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


def _open_question_id(hub: httpx2.Client, chunk_id: str, *, timeout: float = 60.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = hub.get("/api/questions")
        if response.status_code == 200:
            for question in response.json():
                if question["chunk_id"] == chunk_id:
                    return str(question["question_id"])
        time.sleep(0.2)
    raise AssertionError(f"no open question surfaced for {chunk_id}")


def _await_question_delivered(hub_dir: Path, question_id: str, *, point: str, timeout: float = 60.0) -> None:
    """The hub holds exactly one delivery row for ``question_id`` within ``timeout``."""
    deadline = time.monotonic() + timeout
    count = 0
    while time.monotonic() < deadline:
        engine = create_engine_from_url(load_hub_config(hub_dir).db_url)
        with engine.connect() as conn:
            table = hub_schema.answer_deliveries
            count = len(conn.execute(hub_scoped(select(table).where(table.c.question_id == question_id))).all())
        engine.dispose()
        if count:
            break
        time.sleep(0.2)
    assert count == 1, f"question {question_id} has {count} delivery rows after kill at {point}, not exactly one"


def _park_resumes(runner_dir: Path, question_id: str) -> list[str]:
    """The lease id of every recorded resume of the park on ``question_id``."""
    with _audit_connection(runner_dir) as conn:
        table = runner_schema.park_resumes
        rows = conn.execute(select(table.c.lease_id).where(table.c.question_id == question_id)).all()
    return [str(r[0]) for r in rows]


@pytest.mark.parametrize("point", _ANSWER_SWEEP)
def test_kill9_at_answer_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` inside the answer wake resumes the session at most once for the
    question: the park resume rides the woken pid's record, so recovery reads either an open
    park it re-wakes once or a resumed park whose pid is an ordinary recorded generation; either way the hub reads the question
    delivered."""
    landed_file = f"LANDED-{point.replace('.', '_')}.md"
    marker = tmp_path / "answered.marker"
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"

    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        chunk_id = _ingest_graph_chunk(hub, crash_env.forge, landed_file, _asking_graph_yaml(landed_file, marker))
        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        # Armed from the start: unarmed in effect until ON_ANSWER reaches `_wake`.
        runner_proc = start_runner(runner_dir, crash_point=point)
        question_id = _open_question_id(hub, chunk_id)
        marker.write_text("answered\n")
        answered = hub.post(
            f"/api/questions/{question_id}/answers", json={"answer": build_script(landed_file), "answered_by": "sweep"}
        )
        assert answered.status_code == 201, answered.text

        code = wait_death(runner_proc)
        assert code == -9, f"armed runner at {point} exited {code}, not SIGKILL (-9); point never reached?"
        _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)

        runner_proc = start_runner(runner_dir, crash_point=None)
        status = wait_status(hub, chunk_id, {"done", "stopped", "needs_human"})
        assert status in {"done", "needs_human"}, f"chunk did not converge after kill at {point} (last {status!r})"

        resumes = _park_resumes(runner_dir, question_id)
        assert len(resumes) == 1, f"the answer resumed the park {len(resumes)} times after kill at {point}"
        _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)
        # The receipt rides the resume's own record, so the hub reads the question delivered once the outbox drains.
        _await_question_delivered(hub_dir, question_id, point=point)
        if status == "done":
            tree = git_bare(crash_env.origins / "toy-api.git", "log", "--oneline", "--", landed_file)
            commits = [line for line in tree.splitlines() if line.strip()]
            assert len(commits) <= 1, f"{landed_file} landed {len(commits)} times on bare main:\n{tree}"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


# --- The takeover entry — a forced entry over a live worker, killed between its decision and its entry fact ---

_TAKEOVER_CHUNK = "ch_takeover"
_TAKEOVER_LEASE = "lease_takeover"
_TAKEOVER_NOW = datetime(2026, 7, 24, 12, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize("point", _TAKEOVER_SWEEP)
def test_kill9_at_takeover_crash_point(crash_env: CrashEnv, tmp_path: Path, refused_url: str, point: str) -> None:
    """A ``kill -9`` inside a forced takeover entry, after its decision committed, recovers on an unarmed restart:
    the displaced worker is dead, the interrupted takeover is ended, a fresh forced entry is admitted, and the
    invariant checker passes."""
    runner_dir = tmp_path / "runner"
    write_runner_config(
        runner_dir,
        workspace=crash_env.workspace,
        bin_dir=crash_env.bin_dir,
        hub_url=refused_url,
        join=False,
    )
    db_url = load_runner_config(runner_dir).db_url
    # The "live worker": a real process in its own group, whose recorded identity the entry kills by.
    worker = subprocess.Popen(["sleep", "600"], start_new_session=True)
    runner_proc = None
    try:
        start_time = LinuxProcessProbe().start_time(worker.pid)
        assert start_time is not None
        engine = create_engine_from_url(db_url)
        store = registered_fixture_store(engine)
        store.record_mint(
            new_mint(
                NewLease(
                    lease_id=_TAKEOVER_LEASE,
                    chunk_id=_TAKEOVER_CHUNK,
                    graph_id="gr_takeover",
                    node_id="nd_build",
                    node_name="build",
                    epoch=1,
                    retries_max=2,
                    created_at=_TAKEOVER_NOW,
                )
            )
        )
        store.record_spawn(
            _TAKEOVER_LEASE,
            pid=worker.pid,
            process_start_time=start_time,
            pgid=worker.pid,
            session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-takeover"),
            spawned_at=_TAKEOVER_NOW,
        )
        # A fresh heartbeat keeps REAP from closing the seeded lease as a stalled worker before the entry reaches it,
        # however long a loaded machine takes to get the request in.
        store.record_heartbeat(lease_id=_TAKEOVER_LEASE, beat_at=datetime.now(UTC))
        store.record_binding(
            chunk_id=_TAKEOVER_CHUNK,
            environment_id="e1",
            workdir=str(tmp_path),
            bound_at=_TAKEOVER_NOW,
            workspace_id=TEST_WORKSPACE_ID,
        )
        engine.dispose()

        runner_proc = start_runner(runner_dir, crash_point=point)
        await_host(runner_dir, runner_proc)
        runner = runner_socket_api(runner_dir)

        # The runner records the entry's decision, then self-SIGKILLs inside the entry: the client sees the
        # killed connection, never a 201.
        try:
            response = runner.post(f"/api/chunks/{_TAKEOVER_CHUNK}/takeovers", json={"force": True})
        except httpx2.HTTPError:
            pass
        else:
            pytest.fail(f"the armed entry answered {response.status_code}, not a kill")
        code = wait_death(runner_proc)
        assert code == -9, f"armed runner at {point} exited {code}, not SIGKILL (-9); point never reached?"
        violations = offline_violations(runner=load_runner_config(runner_dir))
        assert not violations, "invariant violations after the takeover crash:\n" + "\n".join(map(str, violations))

        # Restart UNARMED: startup recovery finishes the displacement and ends the interrupted entry.
        runner_proc = start_runner(runner_dir, crash_point=None)
        await_host(runner_dir, runner_proc)
        assert _poll(lambda: not runner.get("/api/takeovers").json()["items"], 30), "the takeover was never ended"
        worker.wait(timeout=30)  # the worker is dead, killed by the entry or by the recovery
        assert worker.returncode is not None

        # A fresh forced entry is admitted.
        reopened = runner.post(f"/api/chunks/{_TAKEOVER_CHUNK}/takeovers", json={"force": True})
        assert reopened.status_code == 201, reopened.text
        violations = offline_violations(runner=load_runner_config(runner_dir))
        assert not violations, "invariant violations after recovery:\n" + "\n".join(map(str, violations))
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait()
        terminate(runner_proc)


# --- The close-intent outbox — driven through the built-in `hub` work source, whose closer is ---
# --- local; `land` against the mock forge writes the landing marker that owes the close intent ---


def _close_intent_graph_yaml(landed_file: str) -> str:
    """``default-delivery``: ``build`` commits ``landed_file``, then ``land``, whose ``merged/<repo>`` marker owes
    the item's close intent — so both ``close.*`` windows open only after the runner claims ``build``."""
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": build_script(landed_file),
                "produces": [{"name": "commit", "kind": "git_commit"}],
                "judgement": {
                    "prompt": "verdict('pass', 'the mock harness committed the change; checks are green')\n",
                    "choices": {"pass": {"description": "Committed; hand off to land.", "to": "land"}},
                },
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "land": land_node(),
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


def _no_op_graph_yaml() -> str:
    """``default-delivery``: a no-op ``build``, then a hub node taking ``pass`` — a chunk that converges, no forge."""
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": "pass\n",
                "judgement": {
                    "prompt": "verdict('pass', 'nothing to build')\n",
                    "choices": {"pass": {"description": "Nothing to build; hand off to land.", "to": "land"}},
                },
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "land": {
                "executor": "hub",
                "action": "pass",
                "judgement": {
                    "choices": {
                        "success": {"description": "Delivered.", "to": "done"},
                        "failure": {"description": "Failed to deliver.", "to": "land"},
                    }
                },
            },
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


def _ingest_hub_item_chunk(hub: httpx2.Client, definition_yaml: str) -> tuple[str, str]:
    """Mint ``definition_yaml`` as the packaged default's own name, then create a hub-owned work item — no
    forge issue. Returns ``(chunk_id, ref)``."""
    minted = hub.post("/api/graphs", json={"definition_yaml": definition_yaml})
    assert minted.status_code == 201, minted.text
    created = hub.post("/api/work-sources/hub/items", json={"title": "hub-item crash chunk", "body": "b"})
    assert created.status_code == 201, created.text
    body = created.json()
    chunk_id, ref = body["chunk_id"], body["ref"]
    assert hub.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    assert hub.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready"
    return chunk_id, ref


def _wait_item_delivered(hub: httpx2.Client, ref: str, *, timeout: float) -> dict[str, object] | None:
    """Poll the hub-owned item until its closure is durable — the drain sweep's own
    cadence, not a request/response round trip (unconditional, no config knob to
    shorten). Returns the last-read item, or ``None`` if it never answered."""
    deadline = time.monotonic() + timeout
    item = None
    while time.monotonic() < deadline:
        resp = hub.get(f"/api/work-sources/hub/items/{ref}")
        if resp.status_code == 200:
            item = resp.json()
            if item.get("closure") == "delivered":
                return item
        time.sleep(0.5)
    return item


@pytest.mark.parametrize("point", _CLOSE_SWEEP)
def test_kill9_at_close_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` inside the close-intent outbox's own windows still
    converges: the pending intent survives the crash and the item closes exactly once,
    driven through the built-in ``hub`` work source, landed through ``land`` against the mock forge."""
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"

    # Both close.* windows fire inside the HUB. The item comes from the always-seated built-in `hub`
    # source; the seeded forge repository is what `land` merges through.
    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=point)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        chunk_id, ref = _ingest_hub_item_chunk(hub, _close_intent_graph_yaml(f"close-{point}.txt"))

        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        # The runner's own poll loop is what drives the held chunk's hub-advance calls
        # (#65/#66) — no work for it to claim otherwise, since `land` is hub-executed.
        runner_proc = start_runner(runner_dir, crash_point=None)

        # Unlike every other family here, this crash point fires inside a periodically
        # jittered sweep (`Sweep.all`), not a synchronous request: its first pass runs
        # before the intent exists, so reaching the point can wait up to a full
        # the close-drain interval for the jittered second pass. The default
        # `wait_death` timeout equals that interval exactly, racing its own upper bound.
        code = wait_death(hub_proc, timeout=DEFAULT_SWEEP_INTERVALS[SweepName.CLOSE_DRAIN] + 60.0)
        assert code == -9, f"armed hub at {point} exited {code}, not SIGKILL (-9); point never reached?"
        _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)

        # Restart the hub UNARMED; the runner's replayed hub-advance poll resumes the
        # interrupted run, and the always-on drain sweep retires the surviving intent.
        hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
        await_http(hub, "/api/health", proc=hub_proc)

        status = wait_status(hub, chunk_id, {"done", "stopped", "needs_human"})
        assert status == "done", f"chunk did not converge to done after kill at {point} (last {status!r})"
        _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)

        item = _wait_item_delivered(hub, ref, timeout=60.0)
        assert item is not None and item.get("closure") == "delivered", (
            f"item {ref} did not close after kill at {point} (last read: {item!r})"
        )

        # Exactly-once: the drain never double-closes a ref it already retired.
        hub_engine = create_engine_from_url(load_hub_config(hub_dir).db_url)
        with hub_engine.connect() as conn:
            outcomes = conn.execute(
                hub_scoped(
                    select(hub_schema.work_item_closures.c.outcome).where(
                        (hub_schema.work_item_closures.c.chunk_id == chunk_id)
                        & (hub_schema.work_item_closures.c.source == "hub")
                        & (hub_schema.work_item_closures.c.ref == ref)
                        & (hub_schema.work_item_closures.c.outcome.in_(["closed", "gone"]))
                    )
                )
            ).all()
        assert len(outcomes) == 1, f"ref {ref} carries {len(outcomes)} terminal closure outcomes, not exactly one"
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


# --- The trace export sweep — the hub tells closed steps to an in-test OTLP sink ---

#: Every closed step is exported on the next pass, and a pass runs every second.
_TRACE_SWEEP_SECONDS = 1


def _scaffold_traced_hub(hub_dir: Path) -> None:
    """Scaffold the hub with no configured work source and the trace sweep tuned to a fast,
    zero-settle cadence — its ``[tracing]`` knobs set before the hub ever starts."""
    service_bin = str(Path(sys.executable).parent / "winter-fleet")
    subprocess.run([service_bin, "hub", "init", str(hub_dir)], check=True, capture_output=True, text=True)
    toml = hub_dir / "winter-hub.toml"
    text = toml.read_text()
    for commented, live in (
        ("# sweep_seconds = 60", f"sweep_seconds = {_TRACE_SWEEP_SECONDS}"),
        ("# settle_seconds = 300", "settle_seconds = 0"),
    ):
        assert commented in text, f"scaffolded hub config no longer renders {commented!r}"
        text = text.replace(commented, live, 1)
    toml.write_text(text)


def _trace_cursor_rows(hub_dir: Path) -> list[tuple[int, int]]:
    """Every ``trace_cursor`` row as ``(id, span_count)``, oldest first."""
    engine = create_engine_from_url(load_hub_config(hub_dir).db_url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                hub_scoped(
                    select(hub_schema.trace_cursor.c.id, hub_schema.trace_cursor.c.span_count).order_by(
                        hub_schema.trace_cursor.c.id
                    )
                )
            ).all()
    finally:
        engine.dispose()
    return [(row.id, row.span_count) for row in rows]


def _wait_requests(sink: OtlpSink, count: int, *, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and len(sink.requests) < count:
        time.sleep(0.25)


@pytest.mark.parametrize("point", _TRACE_SWEEP)
def test_kill9_at_trace_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` after the exporter accepted a batch but before its cursor row lands
    re-sends the same span ids on the next pass, and one cursor row then covers them."""
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"
    _scaffold_traced_hub(hub_dir)

    with otlp_sink() as sink:
        # Tracing is on from the hub's first start, before any step closes: the cursor
        # opens at enable time, so a step closed earlier would never be told.
        otel_env = {"OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": sink.traces_endpoint}
        hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=point, extra_env=otel_env)
        runner_proc = None
        hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
        try:
            await_http(hub, "/api/health", proc=hub_proc)
            chunk_id, _ = _ingest_hub_item_chunk(hub, _no_op_graph_yaml())
            write_runner_config(
                runner_dir,
                workspace=crash_env.workspace,
                bin_dir=crash_env.bin_dir,
                hub_url=daemon_url(hub_dir),
            )
            runner_proc = start_runner(runner_dir, crash_point=None)

            code = wait_death(hub_proc, timeout=90.0)
            assert code == -9, f"armed hub at {point} exited {code}, not SIGKILL (-9); point never reached?"
            _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)

            killed_requests = len(sink.requests)
            assert killed_requests == 1, f"expected one accepted export before the kill, saw {killed_requests}"
            told_once = [span.span_id for span in sink.spans()]
            assert told_once, "the export accepted before the kill carried no spans"
            assert all(count == 0 for _, count in _trace_cursor_rows(hub_dir)), (
                "a cursor row recorded spans the killed pass never got to record"
            )

            hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None, extra_env=otel_env)
            await_http(hub, "/api/health", proc=hub_proc)
            status = wait_status(hub, chunk_id, {"done", "stopped", "needs_human"})
            assert status == "done", f"chunk did not converge to done after kill at {point} (last {status!r})"
            _wait_requests(sink, killed_requests + 1, timeout=30.0)
            # Let any step that closed after the re-send be told too, so every cursor row is final.
            time.sleep(_TRACE_SWEEP_SECONDS * 3)
            _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)
        finally:
            hub.close()
            terminate(runner_proc)
            terminate(hub_proc)

        resent = [
            span.span_id
            for request in sink.requests[killed_requests : killed_requests + 1]
            for rs in request.resource_spans
            for ss in rs.scope_spans
            for span in ss.spans
        ]
        all_ids = [span.span_id for span in sink.spans()]
        twice = {span_id: all_ids.count(span_id) for span_id in told_once}
        assert all(count == 2 for count in twice.values()), f"span ids not told exactly twice: {twice}"
        assert set(told_once) <= set(resent), "the first pass after restart did not re-send the killed batch"

        advancing = [count for _, count in _trace_cursor_rows(hub_dir) if count > 0]
        assert advancing, "no cursor row recorded the re-sent batch"
        assert advancing[0] == len(resent), (
            f"the first advancing cursor row covers {advancing[0]} spans, not the re-sent {len(resent)}"
        )
        assert sum(advancing) == len(sink.spans()) - len(told_once), (
            "cursor rows do not cover each post-restart span exactly once"
        )


# --- The egress sweep — the hub writes closed steps and usage as files in a real directory ---

#: A pass runs every second.
_EGRESS_SWEEP_SECONDS = 1


def _scaffold_egress_hub(hub_dir: Path, directory: Path) -> None:
    """Scaffold the hub with no work source and the egress sweep on a fast, zero-settle cadence."""
    service_bin = str(Path(sys.executable).parent / "winter-fleet")
    subprocess.run([service_bin, "hub", "init", str(hub_dir)], check=True, capture_output=True, text=True)
    directory.mkdir()
    toml = hub_dir / "winter-hub.toml"
    head, marker, tail = toml.read_text().partition("[egress]\n")
    assert marker, "scaffolded hub config no longer renders [egress]"
    for commented, live in (
        ('# directory = "/var/lib/blizzard/egress"', f'directory = "{directory}"'),
        ("# sweep_seconds = 60", f"sweep_seconds = {_EGRESS_SWEEP_SECONDS}"),
        ("# settle_seconds = 300", "settle_seconds = 0"),
        ("# min_free_bytes = 1073741824", "min_free_bytes = 0"),
    ):
        assert commented in tail, f"scaffolded hub config no longer renders {commented!r}"
        tail = tail.replace(commented, live, 1)
    toml.write_text(head + marker + tail)


def _egress_cursor_rows(hub_dir: Path) -> list[tuple[str, int, list[str]]]:
    """Every ``egress_cursor`` row as ``(dataset, row_count, files)``, oldest first."""
    engine = create_engine_from_url(load_hub_config(hub_dir).db_url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                hub_scoped(
                    select(
                        hub_schema.egress_cursor.c.dataset,
                        hub_schema.egress_cursor.c.row_count,
                        hub_schema.egress_cursor.c.files,
                    ).order_by(hub_schema.egress_cursor.c.id)
                )
            ).all()
    finally:
        engine.dispose()
    return [(row.dataset, row.row_count, json.loads(row.files)) for row in rows]


def _egress_data_files(directory: Path) -> dict[str, list[dict[str, object]]]:
    """Every placed data file's rows, by its path relative to ``directory``."""
    placed: dict[str, list[dict[str, object]]] = {}
    for path in sorted(directory.glob("*/v1/date=*/*.ndjson.gz")):
        with gzip.open(path, "rt") as handle:
            placed[path.relative_to(directory).as_posix()] = [json.loads(line) for line in handle.read().splitlines()]
    return placed


def _identity(dataset: str, row: dict[str, object]) -> object:
    return row["step_key"] if dataset == "steps" else row["usage_id"]


def _without_export_time(row: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in row.items() if key != "exported_at"}


@pytest.mark.parametrize("point", _EGRESS_SWEEP)
def test_kill9_at_egress_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A kill between placing files and recording the cursor writes the same rows again, in new files."""
    hub_dir, runner_dir, directory = tmp_path / "hub", tmp_path / "runner", tmp_path / "egress"
    _scaffold_egress_hub(hub_dir, directory)

    # On from the first start: the cursor anchors at enable time.
    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=point)
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        chunk_id, _ = _ingest_hub_item_chunk(hub, _no_op_graph_yaml())
        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        runner_proc = start_runner(runner_dir, crash_point=None)

        code = wait_death(hub_proc, timeout=90.0)
        assert code == -9, f"armed hub at {point} exited {code}, not SIGKILL (-9); point never reached?"
        _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)

        killed = _egress_data_files(directory)
        assert killed, "the killed pass had placed no data file"
        manifests = sorted((directory / "_manifests").glob("*.json")) if (directory / "_manifests").exists() else []
        assert bool(manifests) == (point == "egress.after-commit.before-cursor"), (
            f"{point}: the manifest is present exactly when the pass was killed after committing it"
        )
        assert all(count == 0 for _, count, _ in _egress_cursor_rows(hub_dir)), (
            "a cursor row recorded rows the killed pass never got to record"
        )
        killed_bytes = {name: (directory / name).read_bytes() for name in killed}

        hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
        await_http(hub, "/api/health", proc=hub_proc)
        status = wait_status(hub, chunk_id, {"done", "stopped", "needs_human"})
        assert status == "done", f"chunk did not converge to done after kill at {point} (last {status!r})"
        time.sleep(_EGRESS_SWEEP_SECONDS * 4)
        _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)

    placed = _egress_data_files(directory)
    assert {name: (directory / name).read_bytes() for name in killed} == killed_bytes, (
        "a file the killed pass placed was changed"
    )
    for name, rows in killed.items():
        dataset = name.split("/", 1)[0]
        for row in rows:
            later = [
                copy
                for other, copies in placed.items()
                if other not in killed and other.startswith(f"{dataset}/")
                for copy in copies
                if _identity(dataset, copy) == _identity(dataset, row)
            ]
            assert later, f"{dataset} row {_identity(dataset, row)} of the killed pass was never written again"
            assert _without_export_time(later[-1]) == _without_export_time(row)

    named: set[str] = set()
    for dataset, count, files in _egress_cursor_rows(hub_dir):
        if count == 0:
            assert files == []
            continue
        *data, manifest = files
        listed = json.loads((directory / manifest).read_text())["files"]
        assert [entry["path"] for entry in listed] == data
        assert all((directory / name).is_file() for name in data)
        assert sum(entry["rows"] for entry in listed) == count
        assert {entry["dataset"] for entry in listed} == {dataset}
        named.update(data)
    assert named
    assert not named & set(killed), "a cursor row names a file of the pass that was killed before recording it"


# --- The lease trace sweep — the runner tells closed leases to an in-test OTLP sink ---


def _trace_runner_config(runner_dir: Path) -> None:
    """Tune the scaffolded runner's ``[tracing]`` knobs to a fast, zero-settle cadence before it starts."""
    toml = runner_dir / "winter-host.toml"
    text = toml.read_text()
    for commented, live in (
        ("# sweep_seconds = 60", f"sweep_seconds = {_TRACE_SWEEP_SECONDS}"),
        ("# settle_seconds = 300", "settle_seconds = 0"),
    ):
        assert commented in text, f"scaffolded runner config no longer renders {commented!r}"
        text = text.replace(commented, live, 1)
    toml.write_text(text)


def _lease_cursor_rows(runner_dir: Path) -> list[tuple[int, int]]:
    """Every runner ``trace_cursor`` row as ``(id, span_count)``, oldest first."""
    with _audit_connection(runner_dir) as conn:
        rows = conn.execute(
            select(runner_schema.trace_cursor.c.id, runner_schema.trace_cursor.c.span_count).order_by(
                runner_schema.trace_cursor.c.id
            )
        ).all()
    return [(row.id, row.span_count) for row in rows]


@pytest.mark.parametrize("point", _LEASE_TRACE_SWEEP)
def test_kill9_at_lease_trace_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` of the runner after the exporter accepted a batch but before its cursor row
    lands re-sends the same span ids on the next pass, and one cursor row then covers them."""
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"

    with otlp_sink() as sink:
        # Tracing is on from the runner's first start, before any lease closes: the cursor
        # opens at enable time, so a lease closed earlier would never be told.
        otel_env = {"OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": sink.traces_endpoint}
        hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None, work_sources=())
        runner_proc = None
        hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
        try:
            await_http(hub, "/api/health", proc=hub_proc)
            chunk_id, _ = _ingest_hub_item_chunk(hub, _no_op_graph_yaml())
            write_runner_config(
                runner_dir,
                workspace=crash_env.workspace,
                bin_dir=crash_env.bin_dir,
                hub_url=daemon_url(hub_dir),
            )
            _trace_runner_config(runner_dir)
            runner_proc = start_runner(runner_dir, crash_point=point, extra_env=otel_env)

            code = wait_death(runner_proc, timeout=90.0)
            assert code == -9, f"armed runner at {point} exited {code}, not SIGKILL (-9); point never reached?"
            _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)

            killed_requests = len(sink.requests)
            assert killed_requests == 1, f"expected one accepted export before the kill, saw {killed_requests}"
            told_once = [span.span_id for span in sink.spans()]
            assert told_once, "the export accepted before the kill carried no spans"
            assert all(count == 0 for _, count in _lease_cursor_rows(runner_dir)), (
                "a cursor row recorded spans the killed pass never got to record"
            )

            runner_proc = start_runner(runner_dir, crash_point=None, extra_env=otel_env)
            status = wait_status(hub, chunk_id, {"done", "stopped", "needs_human"})
            assert status == "done", f"chunk did not converge to done after kill at {point} (last {status!r})"
            _wait_requests(sink, killed_requests + 1, timeout=30.0)
            # Let any lease that closed after the re-send be told too, so every cursor row is final.
            time.sleep(_TRACE_SWEEP_SECONDS * 3)
            _assert_invariants(runner_dir, hub_dir, when=f"after convergence past {point}", after_recovery=True)
        finally:
            hub.close()
            terminate(runner_proc)
            terminate(hub_proc)

        resent = [
            span.span_id
            for request in sink.requests[killed_requests : killed_requests + 1]
            for rs in request.resource_spans
            for ss in rs.scope_spans
            for span in ss.spans
        ]
        all_ids = [span.span_id for span in sink.spans()]
        twice = {span_id: all_ids.count(span_id) for span_id in told_once}
        assert all(count == 2 for count in twice.values()), f"span ids not told exactly twice: {twice}"
        assert set(told_once) <= set(resent), "the first pass after restart did not re-send the killed batch"

        advancing = [count for _, count in _lease_cursor_rows(runner_dir) if count > 0]
        assert advancing, "no cursor row recorded the re-sent batch"
        assert advancing[0] == len(resent), (
            f"the first advancing cursor row covers {advancing[0]} spans, not the re-sent {len(resent)}"
        )
        assert sum(advancing) == len(sink.spans()) - len(told_once), (
            "cursor rows do not cover each post-restart span exactly once"
        )


# --- The host's own fact lane — a registered host pushes its facts and records the hub's mark ---


def _host_lane(runner_dir: Path) -> tuple[list[int], int | None]:
    """The seqs waiting on the host's own lane, and the hub's answered mark the host recorded."""
    with _audit_connection(runner_dir) as conn:
        pending = conn.execute(
            select(runner_schema.host_outbound_buffer.c.seq).order_by(runner_schema.host_outbound_buffer.c.seq)
        ).scalars()
        buffered = list(pending)
        mark = conn.execute(select(runner_schema.host_high_water_seen.c.seq)).scalar_one_or_none()
    return buffered, mark


def _hub_host_mark(hub_dir: Path, host_id: str) -> int | None:
    """The per-host mark the hub holds for ``host_id``."""
    engine = create_engine_from_url(load_hub_config(hub_dir).db_url)
    try:
        with engine.connect() as conn:
            return conn.execute(
                hub_scoped(
                    select(hub_schema.host_high_water.c.seq).where(hub_schema.host_high_water.c.host_id == host_id)
                )
            ).scalar_one_or_none()
    finally:
        engine.dispose()


@pytest.mark.parametrize("point", _HOST_LANE_SWEEP)
def test_kill9_at_host_lane_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` of a registered host after its hub applied a lane push, before the host records the mark,
    leaves the facts buffered; the restarted host re-pushes them, the hub answers them already applied, and the
    host clears them and records the mark the hub holds."""
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"
    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None, work_sources=())
    runner_proc = None
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        write_runner_config(
            runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=daemon_url(hub_dir)
        )
        # `runner init` registered the host and wrote its token, and the runner stands under it from its start.
        host_token = assigned_token((runner_dir / ".env").read_text(), HOST_TOKEN_VARIABLE)
        assert host_token, "runner init wrote no host token"
        record = hub.get("/api/fleet/host", headers={"Authorization": f"Bearer {host_token}"})
        assert record.status_code == 200, record.text
        host_id = record.json()["host_id"]
        runner_proc = start_runner(runner_dir, crash_point=point)

        code = wait_death(runner_proc, timeout=90.0)
        assert code == -9, f"armed runner at {point} exited {code}, not SIGKILL (-9); point never reached?"
        _assert_invariants(runner_dir, hub_dir, when=f"immediately after kill at {point}", after_recovery=False)
        buffered, mark = _host_lane(runner_dir)
        assert buffered, "the killed push left no fact buffered on the host's lane"
        assert mark is None, f"the host recorded a mark {mark} the killed pass never got to record"
        applied = _hub_host_mark(hub_dir, host_id)
        assert applied is not None and applied >= max(buffered), (applied, buffered)

        runner_proc = start_runner(runner_dir, crash_point=None)
        assert _poll(lambda: (mark := _host_lane(runner_dir)[1]) is not None and mark >= max(buffered), 60.0), (
            f"the restarted host never recorded the hub's mark past {buffered}"
        )
        assert not set(buffered) & set(_host_lane(runner_dir)[0]), "a re-pushed fact stayed on the host's lane"
        _assert_invariants(runner_dir, hub_dir, when=f"after recovery past {point}", after_recovery=True)
    finally:
        hub.close()
        terminate(runner_proc)
        terminate(hub_proc)


def _poll(done: Any, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if done():
            return True
        time.sleep(0.5)
    return False


# --- Tenant deletion — the hub drains a closed tenant in batches and the sweep finishes what a kill cut short ---

#: Work refs the doomed tenant holds beyond its packaged graphs and its chunk history: past one drain batch, so the
#: drain commits a batch and has a next one to begin, and that batch ends among the work refs — the restart and the
#: migration drained after them outlive the epoch owner and the route release drained before them.
_DOOMED_FILLER_ROWS = DRAIN_BATCH_ROWS + 500
_TEARDOWN_HISTORY_AT = datetime(2026, 7, 20, 12, 0, 0, tzinfo=UTC)
_BYSTANDER_FILLER_ROWS = 50

#: The rows each point's kill leaves the deletion fact counting, given the rows the drain removes in all.
_REMOVED_AT_KILL: dict[str, Callable[[int], int]] = {
    "teardown.after-close.before-drain": lambda total: 0,
    "teardown.after-batch.before-next": lambda total: DRAIN_BATCH_ROWS,
    "teardown.after-drain.before-complete": lambda total: total,
}

#: The tables a deletion removes the tenant from: its own rows as it drains, then the tenant itself and its
#: memberships as it completes — the deletion counts every one.
_TEARDOWN_TABLES = [t for t in hub_schema.metadata.sorted_tables if is_tenant_owned(t)] + [
    hub_schema.tenants,
    hub_schema.membership_facts,
]


def _fill_keyed_locks(hub_dir: Path, tenant: str, count: int) -> None:
    """Give ``tenant`` ``count`` lock rows of its own — rows of a table no other row depends on."""
    engine = create_engine_from_url(load_hub_config(hub_dir).db_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                hub_scoped(insert(hub_schema.keyed_locks)),
                [{"tenant_id": tenant, "namespace": "crash-teardown", "key": f"k{n}"} for n in range(count)],
            )
    finally:
        engine.dispose()


def _seed_doomed_history(hub_dir: Path, tenant: str) -> None:
    """Give ``tenant`` a chunk history, pinned to one of its packaged graphs, that its drain takes apart table by table."""
    engine = create_engine_from_url(load_hub_config(hub_dir).db_url)
    try:
        with engine.begin() as conn:
            nodes = hub_schema.graph_nodes.c
            graph_id, node_id = conn.execute(
                hub_scoped(
                    select(nodes.graph_id, nodes.node_id)
                    .where(nodes.tenant_id == tenant, nodes.executor == Executor.RUNNER.value)
                    .order_by(nodes.node_id)
                    .limit(1)
                )
            ).one()
            seed_drainable_history(
                conn,
                TenantId(tenant),
                graph_id=graph_id,
                node_id=node_id,
                at=_TEARDOWN_HISTORY_AT,
                open_refs=_DOOMED_FILLER_ROWS,
            )
    finally:
        engine.dispose()


def _tenant_rows(hub_dir: Path, tenant: str) -> dict[str, set[tuple[object, ...]]]:
    """Every row naming ``tenant``, by table — only tables holding any."""
    engine = create_engine_from_url(load_hub_config(hub_dir).db_url)
    try:
        with engine.connect() as conn:
            rows = {
                t.name: {tuple(row) for row in conn.execute(hub_scoped(select(t).where(t.c.tenant_id == tenant)))}
                for t in _TEARDOWN_TABLES
            }
    finally:
        engine.dispose()
    return {name: held for name, held in rows.items() if held}


def _drained_rows(rows: dict[str, set[tuple[object, ...]]]) -> int:
    """The rows a drain removes — every one but the tenant's own row and its memberships, which completion removes."""
    return sum(len(held) for name, held in rows.items() if name not in {"tenants", "membership_facts"})


def _deletion_fact(hub_dir: Path, tenant: str) -> Row[tuple[object, ...]] | None:
    engine = create_engine_from_url(load_hub_config(hub_dir).db_url)
    try:
        with engine.connect() as conn:
            table = hub_schema.tenant_deletions
            return conn.execute(hub_scoped(select(table).where(table.c.tenant_id == tenant))).one_or_none()
    finally:
        engine.dispose()


def _wait_deleted(hub_dir: Path, tenant: str, *, timeout: float) -> Row[tuple[object, ...]] | None:
    """Poll ``tenant``'s deletion fact until its deletion completes; the last fact read."""
    deadline = time.monotonic() + timeout
    fact = _deletion_fact(hub_dir, tenant)
    while time.monotonic() < deadline and (fact is None or fact.deleted_at is None):
        time.sleep(0.5)
        fact = _deletion_fact(hub_dir, tenant)
    return fact


def _assert_hub_invariants(hub_dir: Path, *, when: str) -> None:
    violations = offline_violations(hub=load_hub_config(hub_dir))
    assert not violations, f"invariant violations {when}:\n" + "\n".join(str(v) for v in violations)


@pytest.mark.parametrize("point", _TEARDOWN_SWEEP)
def test_kill9_at_teardown_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` inside a tenant's deletion — after its close, between two drain batches, or after its drain — is
    finished by the restarted hub's ``tenant_teardown`` sweep: nothing of the tenant is left, its deletion counts
    every row it removed exactly once, and the other tenant keeps every row it had."""
    hub_dir = tmp_path / "hub"
    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None, work_sources=())
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        created = hub.post("/api/admin/tenants", json={"name": "doomed"})
        assert created.status_code == 201, created.text
        doomed = created.json()["tenant_id"]
        listed = hub.get("/api/admin/tenants")
        assert listed.status_code == 200, listed.text
        [bystander] = [t["tenant_id"] for t in listed.json() if t["tenant_id"] != doomed]
        terminate(hub_proc)

        _seed_doomed_history(hub_dir, doomed)
        _fill_keyed_locks(hub_dir, bystander, _BYSTANDER_FILLER_ROWS)
        doomed_before, bystander_before = _tenant_rows(hub_dir, doomed), _tenant_rows(hub_dir, bystander)
        total = _drained_rows(doomed_before)
        assert total > DRAIN_BATCH_ROWS, "the doomed tenant fits one drain batch; no batch would have a next one"

        # Restart armed: the delete request's own inline drain reaches the point and the hub dies mid-request.
        hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=point)
        await_http(hub, "/api/health", proc=hub_proc)
        with contextlib.suppress(httpx2.HTTPError):
            hub.delete(f"/api/admin/tenants/{doomed}")
        code = wait_death(hub_proc, timeout=60.0)
        assert code == -9, f"armed hub at {point} exited {code}, not SIGKILL (-9); point never reached?"

        killed = _deletion_fact(hub_dir, doomed)
        assert killed is not None and killed.deleted_at is None, f"{point}: the deletion is not underway: {killed}"
        assert killed.rows_removed == _REMOVED_AT_KILL[point](total), (
            f"{point}: the deletion counts {killed.rows_removed} rows removed"
        )
        assert _drained_rows(_tenant_rows(hub_dir, doomed)) == total - killed.rows_removed, (
            f"{point}: the rows left and the rows counted removed disagree — a batch and its count split"
        )
        if point == "teardown.after-batch.before-next":
            left = _tenant_rows(hub_dir, doomed)
            assert "epoch_owners" not in left and {"chunk_restarts", "chunk_migrations"} <= left.keys(), (
                f"the kill's batch boundary leaves no half-drained history: {sorted(left)}"
            )
        _assert_hub_invariants(hub_dir, when=f"immediately after kill at {point}")

        # Restart unarmed: the sweep's first pass finds the deletion underway and finishes it.
        hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
        await_http(hub, "/api/health", proc=hub_proc)
        deleted = _wait_deleted(hub_dir, doomed, timeout=60.0)
        assert deleted is not None and deleted.deleted_at is not None, f"deletion not completed after kill at {point}"
        held = sum(len(rows) for rows in doomed_before.values())
        assert deleted.rows_removed == held, (
            f"{point}: the deletion counts {deleted.rows_removed} rows removed, not the {held} the tenant held"
        )
        assert _tenant_rows(hub_dir, doomed) == {}, f"rows of the deleted tenant survive the kill at {point}"
        bystander_after = _tenant_rows(hub_dir, bystander)
        lost = {name: held - bystander_after.get(name, set()) for name, held in bystander_before.items()}
        assert not any(lost.values()), f"the other tenant lost rows across the kill at {point}: {lost}"
        assert hub.delete(f"/api/admin/tenants/{doomed}").status_code == 410
        assert [t["tenant_id"] for t in hub.get("/api/admin/tenants").json()] == [bystander]
        _assert_hub_invariants(hub_dir, when=f"after the deletion completed past {point}")
    finally:
        hub.close()
        terminate(hub_proc)


# --- Acts — a change and the record of who made it, in one transaction ---


def _pauses_and_their_acts(hub_dir: Path, chunk_id: str) -> tuple[list[bool], list[str]]:
    """Each pause fact ``chunk_id`` holds, and the kind of each pause or resume act, oldest first."""
    pauses, acts = hub_schema.chunk_pause_facts, hub_schema.acts
    engine = create_engine_from_url(load_hub_config(hub_dir).db_url)
    try:
        with engine.connect() as conn:
            facts = conn.execute(
                hub_scoped(select(pauses.c.paused).where(pauses.c.chunk_id == chunk_id).order_by(pauses.c.id))
            )
            named = conn.execute(
                hub_scoped(
                    select(acts.c.kind)
                    .where(acts.c.chunk_id == chunk_id, acts.c.kind.in_(["chunk.pause", "chunk.resume"]))
                    .order_by(acts.c.at, acts.c.act_id)
                )
            )
            return [bool(paused) for paused in facts.scalars()], list(named.scalars())
    finally:
        engine.dispose()


@pytest.mark.parametrize("point", _ACT_SWEEP)
def test_kill9_at_act_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` between a pause and the act naming who paused leaves neither; the pause made again once the hub is
    back leaves one of each."""
    hub_dir = tmp_path / "hub"
    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None, work_sources=())
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        created = hub.post("/api/work-sources/hub/items", json={"title": "t", "body": "b"})
        assert created.status_code == 201, created.text
        chunk_id = created.json()["chunk_id"]
        terminate(hub_proc)

        hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=point)
        await_http(hub, "/api/health", proc=hub_proc)
        with contextlib.suppress(httpx2.HTTPError):
            hub.post(f"/api/chunks/{chunk_id}/pause", json={})
        code = wait_death(hub_proc, timeout=60.0)
        assert code == -9, f"armed hub at {point} exited {code}, not SIGKILL (-9); point never reached?"
        assert _pauses_and_their_acts(hub_dir, chunk_id) == ([], []), f"half a pause survives the kill at {point}"
        _assert_hub_invariants(hub_dir, when=f"immediately after kill at {point}")

        hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
        await_http(hub, "/api/health", proc=hub_proc)
        assert hub.post(f"/api/chunks/{chunk_id}/pause", json={}).status_code == 202
        assert _pauses_and_their_acts(hub_dir, chunk_id) == ([True], ["chunk.pause"])
        _assert_hub_invariants(hub_dir, when=f"after the pause made again past {point}")
    finally:
        hub.close()
        terminate(hub_proc)


# --- Ingest — `winter-fleet runner ingest` moves a runner between two hosts registered at one hub ---

_INGEST_MOVING = "r2"
_INGEST_WORKSPACE = "ws-there"


def _runner_cli(
    hub_url: str, *args: str, crash_point: str | None = None, command: tuple[str, ...] = RUNNER_COMMAND
) -> subprocess.CompletedProcess[str]:
    env = runner_spawn_env(hub_url)
    if crash_point is not None:
        env[ENV_CRASH_FENCE] = "1"
        env[ENV_CRASH_POINT] = crash_point
    return subprocess.run([*command, *args], capture_output=True, text=True, env=env, check=False, timeout=120)


def _cli_ok(hub_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    done = _runner_cli(hub_url, *args)
    assert done.returncode == 0, f"{args} failed ({done.returncode}):\n{done.stdout}\n{done.stderr}"
    return done


def _add_file_runner(hub_url: str, root: Path, name: str) -> str:
    """``name`` minted under the host at ``root`` and written to it as a ``[[runner]]`` with its token sealed in its store."""
    with httpx2.Client(base_url=hub_url, timeout=30.0) as client:
        return add_file_runner(HttpHostHubClient(client, token=load_host_config(root).host_token.value), root, name)


def _host_id(hub: httpx2.Client, root: Path) -> str:
    token = assigned_token((root / ".env").read_text(), HOST_TOKEN_VARIABLE)
    assert token, f"{root} holds no host token"
    record = hub.get("/api/fleet/host", headers={"Authorization": f"Bearer {token}"})
    assert record.status_code == 200, record.text
    return str(record.json()["host_id"])


def _ingest_world(hub: httpx2.Client, hub_url: str, here: Path, there: Path) -> str:
    """``here`` and ``there``, each a host registered at the hub, ``there`` holding ``r2`` beside its own runner with
    one row in every runner table, and the hub holding ``r2`` under ``here`` — as `blizzard hub runner-host release`
    then `adopt` leave it. Answers ``r2``'s id."""
    _cli_ok(hub_url, "init", str(here), "--hub", hub_url)
    declare_test_workspace(here)
    # A host is named after its first runner, and two live hosts cannot share a name.
    layout = HostLayout(init_host(there, hub_url=hub_url).root)
    layout.config_path.write_text(layout.config_path.read_text().replace('"runner-local"', '"runner-there"', 1))
    _cli_ok(hub_url, "init", str(there), "--hub", hub_url)
    declare_test_workspace(there)
    _add_file_runner(hub_url, there, _INGEST_MOVING)
    # Its identity is recorded in the store as `init` keeps a runner the hub holds.
    _cli_ok(hub_url, "init", str(there), "--hub", hub_url)
    moving_id = load_host_config(there).sole_runner(_INGEST_MOVING).id
    assert moving_id is not None
    for verb, root in (("releases", there), ("adoptions", here)):
        moved = hub.post(
            f"/api/hosts/{_host_id(hub, root)}/{verb}", json={"by": "crash-sweep", "runner_ids": [moving_id]}
        )
        assert moved.status_code == 200, moved.text
    engine = create_engine_from_url(load_host_config(there).db_url)
    try:
        seed_runner(engine, moving_id, tag="b", workspace_id="workspace-local")
    finally:
        engine.dispose()
    return moving_id


def _sealed_token(root: Path, moving_id: str) -> str | None:
    """The moving runner's token the host at ``root`` holds sealed, opened under that host's own key, or ``None``."""
    config = load_host_config(root)
    stored = opened_hub_token(config.root, config.db_url, moving_id, environ=os.environ)
    assert stored.state is not StoredTokenState.UNREADABLE, f"{root.name}'s token row does not open"
    return stored.value if stored.state is StoredTokenState.OPENED else None


def _ingest_end_state(here: Path, there: Path, moving_id: str) -> dict[str, object]:
    """What an ingest leaves: the runner's rows here and in the source, both host files' runners and workspaces, the
    token each host holds sealed for it."""
    here_engine = create_engine_from_url(load_host_config(here).db_url)
    there_engine = create_engine_from_url(load_host_config(there).db_url)
    try:
        state: dict[str, object] = {
            "here": {name: contents(here_engine, name, runner_id=moving_id) for name in RUNNER_TABLES},
            "there": {name: contents(there_engine, name, runner_id=moving_id) for name in RUNNER_TABLES},
            "here violations": [str(v) for v in invariant_violations(here_engine)],
            "there violations": [str(v) for v in invariant_violations(there_engine)],
        }
    finally:
        here_engine.dispose()
        there_engine.dispose()
    for name, root in (("here", here), ("there", there)):
        config = load_host_config(root)
        state[f"{name} runners"] = sorted((r.name, r.id) for r in config.runners)
        state[f"{name} workspaces"] = sorted(w.id for w in config.workspaces)
        state[f"{name} token"] = _sealed_token(root, moving_id)
    return state


def _expected_ingest(moving: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    """``moving`` as an ingest under ``--workspace-id`` copies it: each binding in the new workspace."""
    return {
        name: sorted(({**row, "workspace_id": _INGEST_WORKSPACE} for row in held), key=repr)
        if name == "env_bindings"
        else held
        for name, held in moving.items()
    }


@pytest.mark.parametrize("point", _INGEST_SWEEP)
def test_kill9_at_ingest_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` of ``winter-fleet runner ingest`` after it copied the runner's rows and sealed its token, or after
    it moved the runner's configuration, is completed by an unarmed re-run: the end state is the one an uninterrupted ingest
    leaves, and both stores hold their invariants at every step."""
    hub_dir = tmp_path / "hub"
    here, there = tmp_path / "here", tmp_path / "there"
    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None, work_sources=())
    hub_url = daemon_url(hub_dir)
    hub = httpx2.Client(base_url=hub_url, timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        moving_id = _ingest_world(hub, hub_url, here, there)
        engine = create_engine_from_url(load_host_config(there).db_url)
        try:
            moving = {name: contents(engine, name, runner_id=moving_id) for name in RUNNER_TABLES}
        finally:
            engine.dispose()
        before = _ingest_end_state(here, there, moving_id)
        token = before["there token"]
        assert token, "the source holds no sealed token"
        here_runners_before = sorted((r.name, r.id) for r in load_host_config(here).runners)
        ingest = ("ingest", str(there), "--runner", _INGEST_MOVING, "--workspace-id", _INGEST_WORKSPACE)

        killed = _runner_cli(hub_url, *ingest, "--dir", str(here), crash_point=point)
        assert killed.returncode == -9, f"armed ingest at {point} exited {killed.returncode}, not SIGKILL (-9):\n" + (
            killed.stdout + killed.stderr
        )
        at_kill = _ingest_end_state(here, there, moving_id)
        assert at_kill["here"] == _expected_ingest(moving), f"{point}: the copy is not whole at the kill"
        assert at_kill["there"] == moving, f"{point}: the source lost rows before its removal"
        assert (at_kill["here violations"], at_kill["there violations"]) == ([], []), at_kill
        # The copy seals the token here; the source's row goes with its rows.
        assert (at_kill["here token"], at_kill["there token"]) == (token, token), at_kill

        resumed = _runner_cli(hub_url, *ingest, "--dir", str(here))
        assert resumed.returncode == 0, resumed.stdout + resumed.stderr
        assert "completed the ingest of runner r2" in resumed.stdout, resumed.stdout
        for root in (here, there):
            violations = offline_violations(runner=load_host_config(root).host_view(), hub=load_hub_config(hub_dir))
            assert not violations, f"invariant violations in {root.name} after the re-run past {point}:\n" + "\n".join(
                str(v) for v in violations
            )
    finally:
        hub.close()
        terminate(hub_proc)

    end = _ingest_end_state(here, there, moving_id)
    assert end == {
        "here": _expected_ingest(moving),
        "there": {name: [] for name in RUNNER_TABLES},
        "here violations": [],
        "there violations": [],
        "here runners": sorted([*here_runners_before, (_INGEST_MOVING, moving_id)]),
        "there runners": before["there runners"],
        "here workspaces": ["workspace-local", _INGEST_WORKSPACE],
        "there workspaces": ["workspace-local"],
        "here token": token,
        "there token": None,
    }, f"{point}: the re-run's end state differs from an uninterrupted ingest's"


# --- Hosted runners — a running host's add and retire, between the hub, the store and the host tick ---

_HOSTRUNNER_ADDED = "r2"


def _hosting(runner_dir: Path) -> tuple[tuple[str, ...], frozenset[str], frozenset[str]]:
    """The store's active and retired hosted runners, and the runners it holds a sealed token for."""
    config = load_host_config(runner_dir)
    engine = create_engine_from_url(config.db_url)
    try:
        host = build_host_stores(engine, errors=runner_store_errors(), clock=SystemClock())
        hosted = host.hosted_runners
        ids = hosted.hosted_runner_ids()
        sealed = frozenset(runner_id for runner_id in ids if host.hub_tokens.sealed(runner_id) is not None)
        return hosted.active(), hosted.retired(), sealed
    finally:
        engine.dispose()


def _listed(host_url: str) -> dict[str, str]:
    """Each runner the host lists, by name, and its state."""
    with httpx2.Client(base_url=host_url, timeout=30.0) as host:
        answer = host.get("/api/host/runners")
        answer.raise_for_status()
        return {item["name"]: item["state"] for item in answer.json()["items"]}


def _await_listed(host_url: str, expected: dict[str, str], *, why: str, timeout: float = 90.0) -> None:
    deadline = time.monotonic() + timeout
    listed: dict[str, str] = {}
    while time.monotonic() < deadline:
        listed = _listed(host_url)
        if listed == expected:
            return
        time.sleep(0.5)
    raise AssertionError(f"{why}: the host lists {listed}, not {expected}")


def _assert_hosting_invariants(runner_dir: Path, hub_dir: Path, *, when: str) -> None:
    violations = offline_violations(runner=load_host_config(runner_dir).host_view(), hub=load_hub_config(hub_dir))
    assert not violations, f"invariant violations {when}:\n" + "\n".join(str(v) for v in violations)


@pytest.mark.parametrize("point", _HOSTRUNNER_SWEEP)
def test_kill9_at_hostrunner_crash_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A ``kill -9`` of a running host inside its add or retire of a runner leaves a store the invariant checker holds
    green, and the restarted host settles it: a runner minted at the hub with no row here is inert and never started;
    one in the store is started and served beside its neighbour; one retired at the hub — recorded here or not — ends
    drained, its sealed token deleted."""
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"
    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None, work_sources=())
    hub_url = daemon_url(hub_dir)
    hub = httpx2.Client(base_url=hub_url, timeout=30.0)
    procs: list[subprocess.Popen[str]] = []
    retiring = point.startswith("hostrunner.retire.")
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        write_runner_config(runner_dir, workspace=crash_env.workspace, bin_dir=crash_env.bin_dir, hub_url=hub_url)
        first = load_host_config(runner_dir).sole_runner()
        assert first.id is not None
        if retiring:
            # Added while the host is stopped, so the armed start serves it beside the first runner.
            _cli_ok(hub_url, "add", _HOSTRUNNER_ADDED, "--project", "default", "--dir", str(runner_dir))
        proc = start_runner(runner_dir, crash_point=point)
        procs.append(proc)
        host_url = await_host(runner_dir, proc)
        if retiring:
            _await_listed(host_url, {first.name: "serving", _HOSTRUNNER_ADDED: "serving"}, why="before the retire")
            verb: tuple[str, ...] = ("retire", "--runner", _HOSTRUNNER_ADDED, "--force")
        else:
            _await_listed(host_url, {first.name: "serving"}, why="before the add")
            verb = ("add", _HOSTRUNNER_ADDED, "--project", "default")
        _runner_cli(hub_url, *verb, "--dir", str(runner_dir), command=LIVE_RUNNER_COMMAND)
        assert wait_death(proc) == -9, f"the armed host did not die at {point}"
        _assert_hosting_invariants(runner_dir, hub_dir, when=f"at the kill at {point}")
        active, retired, sealed = _hosting(runner_dir)
        if point == "hostrunner.add.after-mint.before-rows":
            assert (active, retired, sealed) == ((first.id,), frozenset(), frozenset({first.id})), point

        restarted = start_runner(runner_dir, crash_point=None)
        procs.append(restarted)
        host_url = await_host(runner_dir, restarted)
        if point == "hostrunner.add.after-mint.before-rows":
            # The minted runner has no row here: inert, and recovered by retiring it at the hub and adding again.
            _await_listed(host_url, {first.name: "serving"}, why=f"after {point}")
            assert _hosting(runner_dir) == ((first.id,), frozenset(), frozenset({first.id})), point
        elif point == "hostrunner.add.after-rows.before-start":
            _await_listed(host_url, {first.name: "serving", _HOSTRUNNER_ADDED: "serving"}, why=f"after {point}")
        else:
            _await_listed(host_url, {first.name: "serving"}, why=f"after {point}")
            deadline = time.monotonic() + 90.0
            while True:
                active, retired, sealed = _hosting(runner_dir)
                if active == (first.id,) and len(retired) == 1 and sealed == frozenset({first.id}):
                    break
                assert time.monotonic() < deadline, f"after {point} the retired runner is not drained: {retired}"
                time.sleep(0.5)
        _assert_hosting_invariants(runner_dir, hub_dir, when=f"after the restart past {point}")
    finally:
        hub.close()
        for started in procs:
            terminate(started)
        terminate(hub_proc)


# --- The OpenCode 2 lane: a killed driver leaves its turn running on the service, so each stop path is proven ---
# --- against the service itself (`tests/crash/opencode2.py`); `opencode2.*` points arm inside the driver. ---

_OPENCODE2_POINTS = [p for p in _ALL_POINTS if p.startswith("opencode2.")]
_OPENCODE2_CI_SUBSET: tuple[str, ...] = ("opencode2.drive.after-create.before-prompt",)
_OPENCODE2_SWEEP = _select(_OPENCODE2_POINTS, _OPENCODE2_CI_SUBSET)


@contextlib.contextmanager
def _opencode2_lane(
    crash_env: CrashEnv,
    tmp_path: Path,
    definition: str,
    title: str,
    *,
    levers: tuple[str, ...] = (),
    driver_point: str | None = None,
    daemon_point: str | None = None,
) -> Generator[tuple[httpx2.Client, Path, Service, str, Callable[..., subprocess.Popen[str]]]]:
    """A hub, the engine's service under an isolated home, a runner on OpenCode 2, and one ingested chunk; yields the
    hub client, the runner dir, the service, the chunk, and a starter that (re)starts the runner — armed unless told
    otherwise. ``driver_point`` arms an ``opencode2.*`` point in every driver the runner launches, never in the daemon
    itself; ``daemon_point`` arms a point in the daemon alone."""
    if not (crash_env.bin_dir / "mock-opencode-2").is_file():
        pytest.skip("the provisioned blizzard-mock sibling predates mock-opencode-2 (run `winter provision <env>`)")
    hub_dir, runner_dir = tmp_path / "hub", tmp_path / "runner"
    service = Service.emit(crash_env.bin_dir, tmp_path / "opencode2", levers)
    hub_proc = start_hub(hub_dir, forge_url=crash_env.forge_url, crash_point=None)
    procs: list[subprocess.Popen[str]] = []
    hub = httpx2.Client(base_url=daemon_url(hub_dir), timeout=30.0)
    try:
        await_http(hub, "/api/health", proc=hub_proc)
        chunk_id = ingest(hub, crash_env.forge, definition, title)
        write_runner_config(
            runner_dir,
            workspace=crash_env.workspace,
            bin_dir=crash_env.bin_dir,
            hub_url=daemon_url(hub_dir),
            opencode_binary=service.binary,
            passthrough=(ENV_CRASH_POINT, ENV_CRASH_FENCE) if driver_point is not None else (),
        )

        def start(*, armed: bool = True) -> subprocess.Popen[str]:
            extra = service.daemon_env()
            if armed and driver_point is not None:
                extra |= {ENV_CRASH_POINT: driver_point, ENV_CRASH_FENCE: "1"}
            proc = start_runner(runner_dir, crash_point=daemon_point if armed else None, extra_env=extra)
            procs.append(proc)
            return proc

        yield hub, runner_dir, service, chunk_id, start
    finally:
        hub.close()
        for proc in procs:
            terminate(proc)
        terminate(hub_proc)
        service.stop()


def _first_lease(runner_dir: Path, chunk_id: str, *, timeout: float = 90.0) -> tuple[str, int, str, int]:
    """The chunk's first lease once its worker is recorded: (lease_id, epoch, session_id, pid)."""
    found: list[tuple[str, int, str, int]] = []

    def recorded() -> bool:
        for lease_id, epoch, session_id, pid in sorted(leases_for_chunk(runner_dir, chunk_id), key=lambda row: row[1]):
            if session_id is not None and pid is not None:
                found.append((lease_id, epoch, session_id, pid))
                return True
        return False

    assert _poll(recorded, timeout), f"no recorded worker for {chunk_id}: {leases_for_chunk(runner_dir, chunk_id)}"
    return found[0]


def _judge_pid(runner_dir: Path, lease_id: str, *, timeout: float = 90.0) -> int:
    """The pid of ``lease_id``'s in-flight judgement, once it is recorded."""
    pids: list[int] = []

    def started() -> bool:
        store, engine = _runner_store(runner_dir)
        try:
            pending = store.in_flight_elicitations_by_lease().get(lease_id)
        finally:
            engine.dispose()
        if pending is not None and pending.pid is not None:
            pids.append(pending.pid)
            return True
        return False

    assert _poll(started, timeout), f"no judgement recorded for {lease_id}"
    return pids[0]


def _kill_group(pid: int) -> None:
    """SIGKILL the driver's whole process group — a faithful kill, which never reaches the service."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(pid, signal.SIGKILL)


def _landed_once(crash_env: CrashEnv, landed_file: str) -> None:
    tree = git_bare(crash_env.origins / "toy-api.git", "log", "--oneline", "--", landed_file)
    commits = [line for line in tree.splitlines() if line.strip()]
    assert len(commits) == 1, f"{landed_file} landed {len(commits)} times on bare main:\n{tree}"


@pytest.mark.parametrize("point", _OPENCODE2_SWEEP)
def test_kill9_at_opencode2_driver_point(crash_env: CrashEnv, tmp_path: Path, point: str) -> None:
    """A minting driver SIGKILLed before its turn runs — before the session exists, or after it exists unprompted —
    leaves a worker gone without a result: the runner orphans its session, nothing runs on the service, and the
    chunk recovers."""
    landed_file = f"LANDED-{point.replace('.', '-')}.md"
    definition = opencode2_graph_yaml(script(commit_and_declare(landed_file)))
    with _opencode2_lane(crash_env, tmp_path, definition, landed_file, driver_point=point) as lane:
        hub, runner_dir, service, chunk_id, start = lane
        start()
        lease_id, _, session_id, _ = _first_lease(runner_dir, chunk_id)
        assert wait_for_closure(runner_dir, lease_id, timeout=60) is not None, "the killed driver's lease never closed"
        assert service.idle(session_id), "the killed driver's session still runs on the service"
        assert wait_status(hub, chunk_id, {"done", "escalated"}) == "done", f"the chunk did not land after {point}"
        _assert_invariants(runner_dir, tmp_path / "hub", when=f"after the driver died at {point}", after_recovery=True)
        _landed_once(crash_env, landed_file)


def test_kill9_between_the_boundary_write_and_the_launch_under_opencode2(crash_env: CrashEnv, tmp_path: Path) -> None:
    """The daemon killed after a spawn's invocation boundary is durable but before its driver launched leaves no turn
    on the service: the restart reconciles nothing that runs, and the chunk lands once."""
    point = "spawn.after-boundary-record.before-spawn"
    landed_file = "LANDED-opencode2-boundary.md"
    definition = opencode2_graph_yaml(script(commit_and_declare(landed_file)))
    with _opencode2_lane(crash_env, tmp_path, definition, landed_file, daemon_point=point) as lane:
        hub, runner_dir, _, chunk_id, start = lane
        code = wait_death(start())
        assert code == -9, f"armed runner at {point} exited {code}, not SIGKILL (-9); point never reached?"
        _assert_invariants(runner_dir, tmp_path / "hub", when=f"after {point}", after_recovery=True)
        start(armed=False)
        assert wait_status(hub, chunk_id, {"done"}) == "done", f"the chunk did not land after {point}"
        _assert_invariants(runner_dir, tmp_path / "hub", when=f"after recovering {point}", after_recovery=True)
        _landed_once(crash_env, landed_file)


@pytest.mark.parametrize("stage", ["tool", "child", "resume", "judgement"])
def test_a_driver_killed_mid_turn_is_orphaned_and_its_turn_stopped(
    crash_env: CrashEnv, tmp_path: Path, stage: str
) -> None:
    """A driver SIGKILLed while its turn runs — during a tool, a child's tool, a resumed turn's tool, or the
    judgement's — never reaches the service, so the runner orphans the session: the held tool is interrupted before it
    finishes, and the chunk lands once on the retry."""
    landed_file = f"LANDED-opencode2-mid-{stage}.md"
    marker = tmp_path / f"{stage}.held"
    hold = once(marker, 12)
    build, review, judgement = script(commit_and_declare(landed_file)), None, None
    # The commit lands first, so the hold is the turn's last tool and a stopped turn owes nothing a nudge could not run.
    if stage == "tool":
        build = script(commit_and_declare(landed_file), hold)
    elif stage == "child":
        build = script(commit_and_declare(landed_file), f"subagent({script(hold)!r})")
    elif stage == "resume":
        review = script(hold, "text('REVIEWED')")
    else:
        judgement = judge(hold)
    definition = opencode2_graph_yaml(build, judgement=judgement, review=review)
    with _opencode2_lane(crash_env, tmp_path, definition, landed_file) as lane:
        hub, runner_dir, service, chunk_id, start = lane
        proc = start()
        await_path(marker, proc=proc)
        lease_id, _, session_id, pid = sorted(
            (row for row in leases_for_chunk(runner_dir, chunk_id) if row[3] is not None), key=lambda row: row[1]
        )[-1]
        assert session_id is not None and pid is not None
        assert service.running(session_id), "the held tool is not running on the service"
        _kill_group(_judge_pid(runner_dir, lease_id) if stage == "judgement" else pid)

        await_true(lambda: not service.running(session_id), "the orphaned session stopped running", timeout=30)
        assert wait_status(hub, chunk_id, {"done"}) == "done", f"the chunk did not land after the {stage} kill"
        time.sleep(2)
        assert not marker.with_name(marker.name + ".slept").exists(), "the orphaned turn ran its tool to completion"
        _assert_invariants(runner_dir, tmp_path / "hub", when=f"after a driver killed mid-{stage}", after_recovery=True)
        _landed_once(crash_env, landed_file)


def test_a_forced_takeover_mid_turn_leaves_the_attended_session_running(crash_env: CrashEnv, tmp_path: Path) -> None:
    """A forced takeover kills the driver but hands the session to the operator to attend: orphan never interrupts
    it, so the held tool runs on to completion on the service."""
    landed_file = "LANDED-opencode2-takeover.md"
    marker = tmp_path / "takeover.held"
    definition = opencode2_graph_yaml(script(commit_and_declare(landed_file), once(marker, 6)))
    with _opencode2_lane(crash_env, tmp_path, definition, landed_file) as lane:
        _, runner_dir, service, chunk_id, start = lane
        proc = start()
        runner = runner_api(runner_dir, await_host(runner_dir, proc))
        await_path(marker, proc=proc)
        _, _, session_id, pid = _first_lease(runner_dir, chunk_id)

        opened = runner.post(f"/api/chunks/{chunk_id}/takeovers", json={"force": True})
        assert opened.status_code == 201, opened.text
        await_true(lambda: _gone(pid), "the forced takeover killed the driver")

        await_path(marker.with_name(marker.name + ".slept"), timeout=30)
        await_true(lambda: not service.running(session_id), "the attended session's turn settled on its own")
        _assert_invariants(runner_dir, tmp_path / "hub", when="after a forced takeover mid-turn", after_recovery=False)


def test_a_daemon_restarted_mid_turn_reconciles_the_session_before_restart_resume(
    crash_env: CrashEnv, tmp_path: Path
) -> None:
    """A daemon and its driver both killed mid-turn, as a reboot kills them, leave the turn running on the service:
    the next start reconciles the session — the held tool is interrupted — before any restart resume is dispatched,
    and the resumed lease lands the chunk once."""
    landed_file = "LANDED-opencode2-daemon-restart.md"
    marker = tmp_path / "restart.held"
    definition = opencode2_graph_yaml(script(commit_and_declare(landed_file), once(marker, 12)))
    with _opencode2_lane(crash_env, tmp_path, definition, landed_file) as lane:
        hub, runner_dir, service, chunk_id, start = lane
        proc = start()
        await_path(marker, proc=proc)
        lease_id, epoch, session_id, pid = _first_lease(runner_dir, chunk_id)
        proc.kill()
        proc.wait(timeout=10)
        _kill_group(pid)
        assert service.running(session_id), "the turn did not outlive its driver and daemon"

        log = runner_dir / "daemon.log"
        offset = log.stat().st_size
        start()
        assert wait_status(hub, chunk_id, {"done"}) == "done", "the chunk did not land after the restart"
        assert not marker.with_name(marker.name + ".slept").exists(), "the reconciled turn ran its tool to completion"
        tail = log.read_text()[offset:]
        reconciled = tail.find("stopped 1 turn(s) a crash left running")
        resumed = tail.find("launched opencode driver")
        assert reconciled != -1, f"the restart reconciled nothing:\n{tail[-4000:]}"
        assert resumed == -1 or reconciled < resumed, "a driver launched before the session was reconciled"
        leases = leases_for_chunk(runner_dir, chunk_id)
        assert [row[:3] for row in leases if row[0] == lease_id] == [(lease_id, epoch, session_id)]
        _assert_invariants(runner_dir, tmp_path / "hub", when="after a daemon restart mid-turn", after_recovery=True)
        _landed_once(crash_env, landed_file)


def test_a_service_restarted_mid_turn_fails_the_turn_and_leaves_nothing_running(
    crash_env: CrashEnv, tmp_path: Path
) -> None:
    """A service that restarts while its first tool runs resumes that turn by itself, without its environment: the
    driver sees the changed identity, interrupts the tree on the new service, and fails the turn as the service's
    fault, so nothing of the session runs on the new service and the runner's records stay whole."""
    definition = opencode2_graph_yaml(script("shell('true')"))
    with _opencode2_lane(
        crash_env, tmp_path, definition, "opencode2-service-restart", levers=("RESTARTS_MID_TURN",)
    ) as lane:
        hub, runner_dir, service, chunk_id, start = lane
        start()
        lease_id, _, session_id, _ = _first_lease(runner_dir, chunk_id)
        first = runner_dir / "worker-stdout" / f"{lease_id}.1.stdout"
        await_true(lambda: '"record": "result"' in (first.read_text() if first.exists() else ""), "the turn ended")
        records = [json.loads(line) for line in first.read_text().splitlines() if line.strip()]
        assert {"record": "result", "outcome": "failed"}.items() <= records[-1].items(), records[-1]
        assert any(r.get("kind") == "service" and "restarted" in str(r.get("message")) for r in records), records
        await_true(lambda: service.idle(session_id), "the interrupted session settled on the new service")
        wait_status(hub, chunk_id, {"done", "escalated"})
        _assert_invariants(runner_dir, tmp_path / "hub", when="after a service restart mid-turn", after_recovery=True)


def _gone(pid: int) -> bool:
    """Whether ``pid`` has exited — dead, or a zombie its parent has yet to reap."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return True
    return stat.rsplit(")", 1)[1].split()[0] in {"Z", "X"}
