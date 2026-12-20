"""Operator-facing verbs that reach the local ``RunnerDaemon``: status, the pause brake, the floor clear, requeue,
selftest."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import cast

import click
from pydantic import TypeAdapter

from winter_fleet.cli.collaborators import Response
from winter_fleet.cli.json_output import emit_json, json_errors
from winter_fleet.foundation.clock import IMonotonicClock
from winter_fleet.foundation.credential_renewal import RenewalFailureReason, RenewalResult
from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.foundation.roles import dto
from winter_fleet.foundation.runner_identity_state import IdentityState
from winter_fleet.foundation.subscription_miss import SampleMissReason
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.runner.cli.daemon import DaemonDoor, RunnerDaemon
from winter_fleet.runner.cli.daemon_command import ContainerDaemonCommand
from winter_fleet.runner.cli.status_view import (
    Ok,
    RunnerStatus,
    Unavailable,
    assemble_status,
    harness_health_items,
    needs_harness_health,
)
from winter_fleet.runner.cli.traces import harness_telemetry_lines
from winter_fleet.runner.hub.identity import IdentityVerdict
from winter_fleet.runner.subscriptions.credential_renewer import RENEWAL_FAILURE_TEXT
from winter_fleet.runner.subscriptions.subscription_sampler import MISS_REASON_TEXT
from winter_fleet.wire.decision import DecisionView, OpenDecisionsResponse
from winter_fleet.wire.floor import RUNNER_SPENDS_SUBSCRIPTION
from winter_fleet.wire.lease import LeaseListResponse
from winter_fleet.wire.requeue import CHUNK_NOT_REQUEUEABLE, REQUEUE_BLOCKED_BY_TAKEOVER
from winter_fleet.wire.runner import UnenforceableGateView
from winter_fleet.wire.runner_control import RunnerControlView
from winter_fleet.wire.runner_host import (
    HostEnvironmentListResponse,
    HostSubscriptionListResponse,
    HostSubscriptionView,
)
from winter_fleet.wire.runner_selftest import UNKNOWN_HARNESS, SelfTestView
from winter_fleet.wire.runner_settings import SUBSCRIPTION_UNKNOWN
from winter_fleet.wire.runner_status import (
    AskListResponse,
    EscalationListResponse,
    EscalationView,
    HarnessHealthListResponse,
    IdentityVerdictView,
    OpenTakeoverListResponse,
    RunnerStatusView,
    ServedProjectStatusView,
    ThrottleStatusView,
)
from winter_fleet.wire.runner_traces import RunnerTraceStatusResponse

#: What ``status --json`` does, as the option's help.
STATUS_JSON_HELP = (
    "Print the view as one JSON object, or on failure one error object, instead of text; the exit code is the same."
)
# Each `selftest` poll is a machine-local read of already-computed state, so a short interval is free.
_SELFTEST_POLL_INTERVAL = 0.2
# A CLI-side backstop above the server's own authoritative run budget, so the CLI never spins forever
# against a runner that cannot reach that code.
_SELFTEST_POLL_TIMEOUT = 600.0


def _set_local_paused(*, paused: bool, by: str, door: DaemonDoor) -> None:
    """PATCH the runner singleton's own pause brake — the declarative pattern applied locally."""
    with door("pause" if paused else "start") as daemon:
        _, answer = daemon.decode_answer(
            daemon.patch("/api/runner", json_body={"paused": paused, "by": by}), TypeAdapter(RunnerControlView)
        )
        view = answer
    if paused:
        click.echo(f"runner {view.runner_name} is now locally paused — it starts no new workers")
        if view.hub_paused:
            click.echo(_hub_pause_note("is also", view.runner_id))
        return
    click.echo(f"runner {view.runner_name} is no longer locally paused")
    if view.hub_paused:
        click.echo(_hub_pause_note("stays", view.runner_id))


def _hub_pause_note(stance: str, runner_id: str | None) -> str:
    """The note that the hub's brake is on too, naming the verb that clears it by the runner's id — which
    the runner knows only from its first registration on."""
    if runner_id is None:
        return (
            f"note: it {stance} paused at the hub — this runner has not registered yet, so find its id in"
            " `blizzard hub runner list` to resume it there"
        )
    return f"note: it {stance} paused at the hub — clear that with `blizzard hub runner resume {runner_id}`"


def gate_decision_lines(decisions: list[DecisionView] | Unavailable) -> list[str]:
    """The ``gate decisions`` section: each open decision this runner's gates imposed, or a single line naming the
    refusal in its own words when the read was refused."""
    if isinstance(decisions, Unavailable):
        return ["", f"gate decisions: unavailable — {decisions.words()}"]
    return [
        "",
        f"gate decisions ({len(decisions)}):",
        *(f"  chunk={d.chunk_id}  node={d.node_name}  parked at {d.submitted_at}" for d in decisions),
    ]


def _gates_line(gates: list[str], unenforceable: list[UnenforceableGateView] | None) -> str:
    """The configured gates, each the hub flagged annotated with why it can never hold a chunk; plain until a hub that
    reports flags has answered."""
    reasons = {flag.node: flag.reason for flag in unenforceable or []}
    return ", ".join(f"{g} (not enforceable: {reasons[g]})" if g in reasons else g for g in gates) or "none"


def _served_line(served: list[ServedProjectStatusView] | None) -> str | None:
    """The status's ``serves:`` line — each project the hub resolved, by slug, then each entry no project
    answers to and each configured entry not answered yet, marked so — or ``None`` when nothing names any."""
    if served is None:
        return None
    resolved = [p.slug or p.entry for p in served if p.resolved]
    unresolved = [f'"{p.entry}"' for p in served if p.answered and not p.resolved]
    pending = [f'"{p.entry}"' for p in served if not p.answered]
    parts = [", ".join(resolved)] if resolved else ([] if pending else ["nothing"])
    if unresolved:
        parts.append(f"unresolved: {', '.join(unresolved)}")
    if pending:
        parts.append(f"not yet answered: {', '.join(pending)}")
    return f"  serves: {'; '.join(parts)}"


def _tenant_part(view: RunnerStatusView) -> str:
    """The tenant clause of the status headline — ``"  tenant=acme (tn_1)"`` — or empty until a hub that
    names the runner's tenant has answered."""
    tenant_id = view.tenant_id
    if tenant_id is None:
        return ""
    return f"  tenant={view.tenant_name or tenant_id} ({tenant_id})"


def throttle_lines(throttle: ThrottleStatusView | None) -> list[str]:
    if throttle is None:
        return []
    declining = ", ".join(throttle.declining) or "none"
    floor = throttle.floor
    target = floor.subscription or "runner"
    hold = floor.hold
    answer = "admit" if floor.admits else "hold"
    if hold is not None:
        until = hold.grace_opens_at or hold.expected_reset
        detail = f"{hold.kind} ({hold.window or hold.harness_id or 'usage limit'}), until {until}"
        if hold.awaits_sample:
            detail += f"; reset {hold.expected_reset}, awaiting sample"
    elif (clear := floor.clear) is not None:
        detail = f"hand clear by {clear.by} at {clear.cleared_at}"
    else:
        detail = "open"
    lines = [f"  throttle: {throttle.state} (declining: {declining})", f"    floor ({target}): {answer} — {detail}"]
    for lever in throttle.levers:
        lines.append(
            f"    {lever.name} ({lever.setting}): {'admit' if lever.admits else 'hold'}"
            f" — {lever.reading}; until {lever.until or 'none'}"
        )
    lines.append(f"    on_decline: {throttle.on_decline}; on_usage_limit: {throttle.on_usage_limit}")
    return lines


@dto
@dataclass(frozen=True)
class SessionLabel:
    """A parked session's identity as a trailing clause — ``"  session=code (opus, high)"``.

    Empty when the escalation carries none of the three, so a bare line reads as
    "not recorded" rather than inventing one."""

    escalation: EscalationView

    @property
    def text(self) -> str:  # ast-grep-ignore: bzh:property-delegates
        pool = self.escalation.session_name
        config = ", ".join(str(v) for v in (self.escalation.model, self.escalation.effort) if v)
        if not pool and not config:
            return ""
        if not pool:
            return f"  session=({config})"
        return f"  session={pool}" + (f" ({config})" if config else "")


@click.command(cls=ContainerDaemonCommand, collaborators={"door": DaemonDoor})
@click.option("--json", "as_json", is_flag=True, default=False, help=STATUS_JSON_HELP)
def status(directory: str, runner_url: str | None, runner: str | None, as_json: bool, door: DaemonDoor) -> None:
    """The machine-local view: capacities, held environments, open asks, escalations, open takeovers.
    Every section is this runner's own local read, so the view renders fully with the
    hub unreachable; hub reachability is itself reported, not assumed."""
    with json_errors(as_json):
        view = _read_status(door)
    if as_json:
        emit_json(view)
    else:
        _render_status(view)


def _read_status(door: DaemonDoor) -> RunnerStatus:
    """Every read ``status`` makes, decoded and assembled; nothing is printed before they have all answered."""
    with door("status") as daemon:
        runner_id = daemon.runner_id()
        view_resp = daemon.get("/api/runner")
        leases_resp = daemon.get("/api/leases")
        envs_resp = daemon.get_from_host("/api/host/environments")
        asks_resp = daemon.get("/api/asks", params={"open": "true"})
        escalations_resp = daemon.get("/api/escalations")
        takeovers_resp = daemon.get("/api/takeovers")
        subscriptions_resp = daemon.get_from_host("/api/host/subscriptions")
        _, escalations_answer = daemon.decode_answer(escalations_resp, TypeAdapter(EscalationListResponse))
        harness_health: HarnessHealthListResponse | None = None
        if needs_harness_health(escalations_answer):
            _, harness_health = daemon.decode_answer(
                daemon.get("/api/harness-health"), TypeAdapter(HarnessHealthListResponse)
            )
        # Not raised on: a runner that cannot serve its trace status still renders every other section.
        traces_resp = daemon.send("get", "/api/traces/status")
        # Not raised on: the decisions live on the hub, so a hub that cannot answer costs only this section.
        decisions_resp = daemon.send("get", "/api/gate-decisions")

    return assemble_status(
        runner_id=runner_id,
        view=daemon.decode_answer(view_resp, TypeAdapter(RunnerStatusView))[1],
        leases=daemon.decode_answer(leases_resp, TypeAdapter(LeaseListResponse))[1],
        environments=daemon.decode_answer(envs_resp, TypeAdapter(HostEnvironmentListResponse))[1],
        asks=daemon.decode_answer(asks_resp, TypeAdapter(AskListResponse))[1],
        escalations=escalations_answer,
        takeovers=daemon.decode_answer(takeovers_resp, TypeAdapter(OpenTakeoverListResponse))[1],
        subscriptions=daemon.decode_answer(subscriptions_resp, TypeAdapter(HostSubscriptionListResponse))[1],
        harness_health=harness_health,
        traces=_optional(daemon, traces_resp, TypeAdapter(RunnerTraceStatusResponse)),
        decisions=_optional(daemon, decisions_resp, TypeAdapter(OpenDecisionsResponse)),
    )


def _optional[T](daemon: RunnerDaemon, response: Response, adapter: TypeAdapter[T]) -> T | Unavailable:
    """An optional section's answer, or the refusal it drew — its status, problem type and words."""
    reading = daemon.refusal(response)
    if reading is None:
        return daemon.decode_answer(response, adapter)[1]
    # ast-grep-ignore: bzh:cli-refusal-body-confined
    return Unavailable.of(response.status_code, reading)


def _render_status(status: RunnerStatus) -> None:
    view = status.runner
    click.echo(
        f"runner {view.runner_name} ({view.runner_id or 'not registered'}){_tenant_part(view)}"
        f"  workspace={view.workspace_id}"
    )
    identity = view.identity
    if identity is not None:
        echo_identity(identity)
    pause = view.pause
    brakes = [name for name, on in (("local", pause.local), ("hub", pause.hub)) if on]
    brake_state = f"paused [{'+'.join(brakes)}]" if pause.effective else "running"
    reason = f" — {pause.local_reason}" if pause.local_reason else ""
    click.echo(f"  {brake_state}{reason}")
    for line in throttle_lines(view.throttle):
        click.echo(line)
    cap = view.capacities
    bindings = cap.bindings
    click.echo(f"  capacity: {cap.used}/{cap.agents} used")
    for b in bindings:
        resolved = "" if b.project_id else " (unresolved)"
        click.echo(f"    {b.project}{resolved} -> {b.workspace_id}: {b.used} working")
    for conflict in view.routing_conflicts:
        click.echo(
            f"  NOT CLAIMING: {', '.join(conflict.entries)} all resolve to project {conflict.project_id}"
            " — bind each project once"
        )
    hub = view.hub
    reachability = "reachable" if hub.reachable else "unreachable"
    contact = hub.last_contact_at or "never"
    click.echo(f"  hub: {reachability} (last contact {contact}), {hub.buffer_depth} fact(s) buffered")
    click.echo(f"  last tick: {view.last_tick_at or 'never'}")
    click.echo(f"  gates: {_gates_line(view.gates, view.unenforceable_gates)}")
    served = _served_line(view.served_projects)
    if served is not None:
        click.echo(served)

    leases = status.leases
    click.echo(f"\nleases ({len(leases)}):")
    for lease in leases:
        click.echo(f"  {lease.lease_id}  {lease.state!s:<12} chunk={lease.chunk_id} node={lease.node_name}")

    envs = status.held_environments
    click.echo(f"\nheld environments ({len(envs)}):")
    for env in envs:
        click.echo(f"  {env.environment_id}  chunk={env.chunk_id}  held since {env.held_since}")
    # Absent from a runner that predates the field; each one still holds its lease and agent slot.
    unmatched = status.unmatched_bindings
    if unmatched:
        click.echo(f"\nheld bindings matching no workspace ({len(unmatched)}):")
        for binding in unmatched:
            click.echo(
                f"  {binding.environment_id}  chunk={binding.chunk_id}  workdir={binding.workdir}"
                f"  held since {binding.held_since}"
            )

    asks = status.open_asks
    click.echo(f"\nopen asks ({len(asks)}):")
    for ask in asks:
        opts = f"  [{'|'.join(ask.options or [])}]" if ask.options else ""
        click.echo(f"  {ask.question_id}  (chunk {ask.chunk_id}): {ask.question}{opts}")

    gates = status.gate_decisions
    for line in gate_decision_lines(gates.answer if isinstance(gates, Ok) else gates):
        click.echo(line)

    escalations = status.escalations
    click.echo(f"\nescalations ({len(escalations)}):")
    for esc in escalations:
        click.echo(f"  chunk {esc.chunk_id}  node={esc.node_id}  since {esc.closed_at}{SessionLabel(esc).text}")
        if esc.wrapped_takeover_command:
            click.echo(f"    takeover: {esc.wrapped_takeover_command}")
        click.echo(f"    resume: {esc.resume_command}")
        if esc.cause:
            click.echo(f"    cause: {esc.cause}")
        if esc.cause == EscalationCause.NO_ACCEPTABLE_HARNESS:
            for health in harness_health_items(status):
                availability = "available" if health.available else "unavailable"
                click.echo(f"    harness {health.harness_id}: {availability}, cause={health.cause or 'none'}")

    takeovers = status.open_takeovers
    click.echo(f"\nopen takeovers ({len(takeovers)}):")
    for tko in takeovers:
        click.echo(f"  chunk {tko.chunk_id}  takeover={tko.takeover_id}  held since {tko.held_since}")

    subscriptions = status.subscriptions
    click.echo(f"\nsubscriptions ({len(subscriptions)}):")
    for sub in subscriptions:
        if sub.sampled_at is None:
            click.echo(f"  {sub.slug} ({sub.provider}): never sampled")
        elif sub.ok and sub.condition is None:
            click.echo(f"  {sub.slug} ({sub.provider}): ok, sampled at {sub.sampled_at}")
        else:
            reason = sub.miss_reason if sub.miss_reason is not None else sub.condition
            miss_text = _miss_reason_text(reason)
            click.echo(f"  {sub.slug} ({sub.provider}): miss ({miss_text}), last attempt {sub.sampled_at}")
        renewal = renewal_text(sub)
        if renewal is not None:
            click.echo(f"    renewal: {renewal}")

    if isinstance(status.traces, Unavailable):
        harness_lines = [f"harness telemetry: unavailable — {status.traces.words()}"]
    else:
        harness_lines = harness_telemetry_lines(status.traces.answer.harness_telemetry)
    if harness_lines:
        click.echo()
        for line in harness_lines:
            click.echo(line)


@click.command(cls=ContainerDaemonCommand, collaborators={"door": DaemonDoor})
@click.option("--by", "by", default="operator", help="Who is pausing, recorded as the actor.")
def pause(directory: str, runner_url: str | None, runner: str | None, by: str, door: DaemonDoor) -> None:
    """Pause this runner: it starts no new workers until ``blizzard runner start``, and works with the hub
    unreachable. Running workers are left alone — this is not a drain — but while paused a stalled worker is not
    killed and an exhausted retry budget does not escalate. Separate from a pause set at the hub; each is cleared
    where it was set."""
    _set_local_paused(paused=True, by=by, door=door)


@click.command(cls=ContainerDaemonCommand, collaborators={"door": DaemonDoor})
@click.option("--by", "by", default="operator", help="Who is starting, recorded as the actor.")
def start(directory: str, runner_url: str | None, runner: str | None, by: str, door: DaemonDoor) -> None:
    """Clear the pause ``blizzard runner pause`` set: this runner starts new workers again.

    Works with the hub unreachable. A runner also paused at the hub stays paused until
    ``blizzard hub runner resume <runner_id>`` clears that one too."""
    _set_local_paused(paused=False, by=by, door=door)


@click.command("clear-floor", cls=ContainerDaemonCommand, collaborators={"door": DaemonDoor})
@click.option(
    "--subscription",
    "subscription",
    default=None,
    help="The declared subscription whose usage-limit floor to open, for every runner spending it.",
)
@click.option("--by", "by", default="operator", help="Who is clearing, recorded as the actor.")
def clear_floor(
    subscription: str | None,
    directory: str,
    runner_url: str | None,
    runner: str | None,
    by: str,
    door: DaemonDoor,
) -> None:
    """Open a usage-limit floor now, before its reset: a subscription's with ``--subscription``, for every runner
    spending it, or with ``--runner`` the floor of a runner spending none. Exactly one of the two.

    A runner that spends a subscription refuses ``--runner``, naming the subscription to clear instead."""
    if (subscription is None) == (runner is None):
        raise click.UsageError("exactly one of --subscription and --runner is required")
    with door("clear-floor") as daemon:
        if subscription is not None:
            resp = daemon.send_to_host(
                "post", f"/api/host/subscriptions/{subscription}/floor/clear", json_body={"by": by}
            )
            if (reading := daemon.refusal(resp)) is not None:
                if reading.type == SUBSCRIPTION_UNKNOWN:
                    raise click.ClickException(f"clear-floor: the host declares no subscription {subscription!r}")
                raise daemon.refused(resp, reading)
        else:
            resp = daemon.send("post", "/api/runner/floor/clear", json_body={"by": by})
            if (reading := daemon.refusal(resp)) is not None:
                if reading.type == RUNNER_SPENDS_SUBSCRIPTION:
                    held = reading.detail
                    slug = cast(dict[str, object], held).get("slug") if isinstance(held, dict) else None
                    raise click.ClickException(
                        f"clear-floor: runner {runner} spends subscription {slug!r} — its floor is that "
                        f"subscription's; clear it with `blizzard runner clear-floor --subscription {slug}`"
                    )
                raise daemon.refused(resp, reading)
    target = f"subscription {subscription}" if subscription is not None else f"runner {runner}"
    click.echo(f"cleared the usage-limit floor of {target} — held starts go ahead on their next ask")


@click.command(cls=ContainerDaemonCommand, collaborators={"door": DaemonDoor})
@click.argument("chunk_id")
@click.option(
    "--note", default=None, help="A note reaching every later session on the chunk, recorded under this runner."
)
def requeue(
    chunk_id: str, note: str | None, directory: str, runner_url: str | None, runner: str | None, door: DaemonDoor
) -> None:
    """Hand a needs_human chunk back to this runner after a human has worked it: one more try at its current
    node, with its retry budget carried over. The runner keeps its claim, so the chunk never returns to the
    hub's queue. Refused while a takeover of the chunk is open, when the chunk is not needs_human, or when
    this runner holds no environment for it; repeating a pending requeue changes nothing."""
    with door("requeue") as daemon:
        resp = daemon.send(
            "post", f"/api/chunks/{chunk_id}/requeues", json_body={"note": note} if note is not None else None
        )
        if (reading := daemon.refusal(resp)) is not None:
            if reading.type in (REQUEUE_BLOCKED_BY_TAKEOVER, CHUNK_NOT_REQUEUEABLE):
                raise click.ClickException(f"requeue: chunk {chunk_id} was not requeued: {reading.message}")
            raise daemon.refused(resp, reading)
    click.echo(f"requeued chunk {chunk_id} — a fresh attempt will spawn at its current node")


@click.command(cls=ContainerDaemonCommand, collaborators={"door": DaemonDoor, "monotonic_clock": IMonotonicClock})
@click.argument("coding_harness")
def selftest(
    coding_harness: str,
    directory: str,
    runner_url: str | None,
    runner: str | None,
    door: DaemonDoor,
    monotonic_clock: IMonotonicClock,
) -> None:
    """Check CODING_HARNESS still works before an unattended period: runs it against a throwaway scratch repo
    — a spawn, a trivial edit and commit, a verdict, an automated resume, and the resume command — touching
    no chunk, environment, or hub. Prints each check and exits non-zero when any fails; refused for an
    unknown coding harness."""
    with door("selftest") as daemon:
        resp = daemon.send("post", "/api/selftests", json_body={"harness": coding_harness})
        if (reading := daemon.refusal(resp)) is not None:
            if reading.type == UNKNOWN_HARNESS:
                raise click.ClickException(f"selftest: no coding harness {coding_harness!r}: {reading.message}")
            raise daemon.refused(resp, reading)
        _, answer = daemon.decode_answer(resp, TypeAdapter(SelfTestView))
        run = answer
        deadline = monotonic_clock.monotonic() + _SELFTEST_POLL_TIMEOUT
        while run.status == "running":
            if monotonic_clock.monotonic() > deadline:
                raise click.ClickException(
                    f"selftest {run.id} did not finish within {_SELFTEST_POLL_TIMEOUT:g}s — the runner may be wedged"
                )
            monotonic_clock.sleep(_SELFTEST_POLL_INTERVAL)
            path = f"/api/selftests/{run.id}"
            _, answer = daemon.decode_answer(daemon.get(path), TypeAdapter(SelfTestView))
            run = answer

    for check in run.checks:
        mark = "PASS" if check.passed else "FAIL"
        click.echo(f"[{mark}] {check.name}: {check.detail}")
    if run.status != "passed":
        if run.error:
            click.echo(f"selftest error: {run.error}", err=True)
        click.echo(f"selftest {run.id} FAILED for {coding_harness}", err=True)
        raise click.exceptions.Exit(1)
    click.echo(f"selftest {run.id} passed for {coding_harness}")


def _miss_reason_text(reason: SampleMissReason | Unrecognized | None) -> str:
    if reason is None:
        return "None"
    if isinstance(reason, SampleMissReason):
        return MISS_REASON_TEXT[reason]
    return str(reason)


def renewal_text(sub: HostSubscriptionView) -> str | None:
    """One subscription's newest credential renewal in operator words, from the wire's typed
    fields alone — ``None`` when it was never renewed."""
    result = sub.renewal_result
    if result is None:
        return None
    attempted_at = sub.renewal_attempted_at
    if result is RenewalResult.RENEWED:
        return f"renewed at {attempted_at}"
    if result is RenewalResult.FAILED:
        reason = sub.renewal_failure_reason
        cause = RENEWAL_FAILURE_TEXT[reason] if isinstance(reason, RenewalFailureReason) else "unknown cause"
        return f"failed ({cause}) at {attempted_at}"
    return f"attempted at {attempted_at}, outcome not recorded"


def _verdict(view: IdentityVerdictView, state: IdentityState) -> IdentityVerdict:
    return IdentityVerdict(
        state=state,
        store_runner_id=view.store_runner_id,
        token_runner_id=view.token_runner_id,
        checked_at=datetime.fromisoformat(view.checked_at) if view.checked_at is not None else None,
        reset_command=view.reset_command,
        reason=view.reason,
    )


def echo_identity(view: IdentityVerdictView) -> None:
    if isinstance(view.state, Unrecognized):
        # A state a newer runner reports: show it, and claim no refusal or remedy for it.
        click.echo(f"  identity: unknown identity state {view.state.raw!r}")
        return
    verdict = _verdict(view, view.state)
    if verdict.state is IdentityState.UNCHECKED:
        click.echo("  identity: unchecked — waiting for the hub to answer which runner the token belongs to")
        return
    refusal = verdict.refusal()
    if refusal is None:
        return
    label = "HALTED" if verdict.halted_by_standing() else "REFUSING"
    remedy = verdict.remedy()
    click.echo(f"  {label}: {refusal}" + (f" — {remedy}" if remedy is not None else ""))
