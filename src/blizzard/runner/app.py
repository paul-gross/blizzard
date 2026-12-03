"""Wire the served runner app from the host graph (``bzh:dependency-injection``).

The single place collaborators are constructed and injected. ``create_app`` does **not**
open the store, which lets the OpenAPI exporter and unit tests build the app without a
migrated database; the startup revision guard and the offline ``migrate`` verb own it."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import os
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

import httpx2
from fastapi import APIRouter, Depends, FastAPI, Request, params
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import HTTPException, RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from blizzard import __version__
from blizzard.foundation.clock import ControlledClock, IClock, IMonotonicClock, SystemClock, SystemMonotonicClock
from blizzard.foundation.flags import FlagOffError, FlagRegistry, Flags, resolve_flags
from blizzard.foundation.logging import get_logger
from blizzard.foundation.platform_tracing.attributes import annotate
from blizzard.foundation.platform_tracing.handle import DISABLED_TELEMETRY, IPlatformTracing
from blizzard.foundation.registry.interface import Lifetime, ScopeClosed, ServiceAbsent, port
from blizzard.foundation.registry.scopes import OwnedChild, Resolver, ScopeValues, open_child, supply
from blizzard.foundation.roles import collaborator
from blizzard.foundation.store.readiness import ReadinessService
from blizzard.foundation.trace_export.settings import TracingSettings
from blizzard.foundation.web import Frontend, install_schema_components
from blizzard.runner.api.analytics import router as analytics_router
from blizzard.runner.api.app_roles import (
    AppHubClient,
    ArchivedTranscriptClient,
    BorrowedRunner,
    HostDeclaredSubscriptions,
    HostServedWorkspaces,
    HubProxyClient,
    SessionSecret,
)
from blizzard.runner.api.artifacts import router as artifacts_router
from blizzard.runner.api.asks import router as asks_router
from blizzard.runner.api.attachments import router as attachments_router
from blizzard.runner.api.chunk_asks import router as chunk_asks_router
from blizzard.runner.api.chunk_detail import router as chunk_detail_router
from blizzard.runner.api.chunk_notes import router as chunk_notes_router
from blizzard.runner.api.clock import host_clock_router
from blizzard.runner.api.control import router as control_router
from blizzard.runner.api.dashboard import router as dashboard_router
from blizzard.runner.api.escalations import router as escalations_router
from blizzard.runner.api.events import router as events_router
from blizzard.runner.api.facts import router as facts_router
from blizzard.runner.api.federation import (
    FederationSettings,
    NeedsFederationBounce,
    SuperuserRequired,
    require_human_api,
    require_human_session,
    superuser_required_response,
)
from blizzard.runner.api.federation import router as auth_router
from blizzard.runner.api.finding import router as finding_router
from blizzard.runner.api.flag_guard import refuse_flag_off
from blizzard.runner.api.flags import router as flags_router
from blizzard.runner.api.fleet_summary import router as fleet_summary_router
from blizzard.runner.api.floor import host_router as host_floor_router
from blizzard.runner.api.floor import runner_router as runner_floor_router
from blizzard.runner.api.garden import router as garden_router
from blizzard.runner.api.gate_decisions import router as gate_decisions_router
from blizzard.runner.api.git_commits import router as git_commits_router
from blizzard.runner.api.harness_health import router as harness_health_router
from blizzard.runner.api.health import router as health_router
from blizzard.runner.api.heartbeat import router as heartbeat_router
from blizzard.runner.api.history import router as history_router
from blizzard.runner.api.host import router as host_router
from blizzard.runner.api.host_records import router as host_records_router
from blizzard.runner.api.host_records import writes as host_record_writes_router
from blizzard.runner.api.host_runners import router as host_runners_router
from blizzard.runner.api.host_runners import writes as host_runner_writes_router
from blizzard.runner.api.host_settings import router as host_settings_router
from blizzard.runner.api.hub_proxy import UpstreamRefusal, relay_upstream_refusal
from blizzard.runner.api.hub_token import router as hub_token_router
from blizzard.runner.api.invariants import router as host_invariants_router
from blizzard.runner.api.invocation_usage import router as invocation_usage_router
from blizzard.runner.api.leases import router as leases_router
from blizzard.runner.api.otlp_receiver import router as otlp_receiver_router
from blizzard.runner.api.problems import RunnerProblem
from blizzard.runner.api.readiness import router as readiness_router
from blizzard.runner.api.requeues import router as requeues_router
from blizzard.runner.api.resolution import host_request, refuse_absent_service, refuse_closed_runner
from blizzard.runner.api.scope import router as scope_router
from blizzard.runner.api.selftests import router as selftests_router
from blizzard.runner.api.session_end import router as session_end_router
from blizzard.runner.api.settings import SettingsProblem
from blizzard.runner.api.settings import router as settings_router
from blizzard.runner.api.takeovers import router as takeovers_router
from blizzard.runner.api.ticks import host_router as host_ticks_router
from blizzard.runner.api.ticks import router as ticks_router
from blizzard.runner.api.traces import router as traces_router
from blizzard.runner.api.transcript_segments import router as transcript_segments_router
from blizzard.runner.api.transcripts import router as transcripts_router
from blizzard.runner.api.usage import router as usage_router
from blizzard.runner.api.wiring import (
    HostRunnerRegistry,
    RunnerRegistry,
    ServedRunner,
    ServedWorkspace,
    bind_runner,
)
from blizzard.runner.api.work_items import router as work_items_router
from blizzard.runner.api.workspace_prompt import router as workspace_prompt_router
from blizzard.runner.auth.hub_auth_mode import IHubAuthMode
from blizzard.runner.auth.jti_cache import IJtiCache
from blizzard.runner.composition import (
    HostProcess,
    HostRunnerReconcile,
    HostRunnerSet,
    IRunnerDrivers,
    IRunnerStart,
    IWiredRunner,
    LiveRunner,
    NoDrivers,
    RegistryOverrides,
    RunnerCompose,
    RunnerProcess,
    StartupNote,
    close_after,
    floor_clear_service,
    hermetic_hub_proxy_client,
    selftest_service,
)
from blizzard.runner.config import HostWorkspace, RunnerConfig, SubscriptionDeclaration
from blizzard.runner.environments.workspaces import IWorkspaces
from blizzard.runner.events.broker import EventBroker, RunnerEventPublisher
from blizzard.runner.events.publisher import IRunnerEventPublisher
from blizzard.runner.harness.health_cache import IReadHarnessHealth
from blizzard.runner.harness.registry import HarnessRegistry, IHarnessRegistry
from blizzard.runner.host_config import BuiltRunner, HaltedRunner, HostConfig
from blizzard.runner.host_root import HostRoot, OpenedHost, open_host_free
from blizzard.runner.hub.client import ITokenIdentityReader
from blizzard.runner.hub.held_token import ICurrentHubToken
from blizzard.runner.hub.host_identity import ICurrentHostIdentity
from blizzard.runner.hub.host_registration import ICurrentHostRegistration
from blizzard.runner.hub.identity import (
    ICurrentIdentityVerdict,
    ICurrentRunnerIdentity,
    IIdentityOnContact,
)
from blizzard.runner.hub.sealed_tokens import HubTokens
from blizzard.runner.leases.activity import LocalLeaseService
from blizzard.runner.leases.asks import AskService, ask_service
from blizzard.runner.leases.liveness import LeaseLivenessService
from blizzard.runner.leases.session import LeaseSessionService
from blizzard.runner.lifecycle.judgement.git_commit_declaration import GitCommitDeclarationService
from blizzard.runner.lifecycle.takeover import TakeoverService
from blizzard.runner.loop.step_passes import HostPassStepper
from blizzard.runner.loop_wiring import ResumeMarking, RunnerStepper
from blizzard.runner.operator.attachments import AttachmentService
from blizzard.runner.operator.requeue import RequeueService
from blizzard.runner.process.child_env import IToolProfile
from blizzard.runner.process.child_processes import IChildProcesses
from blizzard.runner.process.internal.linux_process_probe import LinuxProcessProbe
from blizzard.runner.process.internal.subprocess_child_processes import SubprocessChildProcesses
from blizzard.runner.route_paths import RUNNER_ROUTE_PREFIX, RUNNERS_SEGMENT, is_api_path
from blizzard.runner.selftest.service import SelfTestService
from blizzard.runner.settings.authoring import RunnerSettingsAuthoring
from blizzard.runner.settings_reader import RunnerSettingsReader
from blizzard.runner.status.invariants import HostInvariantCheck
from blizzard.runner.status.view import RunnerStatusService
from blizzard.runner.stores import HostReadStores, HostStores, IRunnerBinding, RunnerReadStores, RunnerStores
from blizzard.runner.throttle.floor_clear import RunnerFloorClearService
from blizzard.runner.throttle.pause import PauseService, pause_service
from blizzard.runner.tracing.exclusion import is_excluded
from blizzard.runner.tracing.platform import identity_stamp
from blizzard.runner.tracing.receiving import TelemetryReceiver
from blizzard.runner.tracing.replay import LeaseTraceReplay
from blizzard.runner.tracing.status import LeaseTraceStatusReader
from blizzard.runner.transcripts.service import TranscriptService
from blizzard.wire.components import RUNNER_SCHEMA_COMPONENTS


@collaborator
@dataclass(frozen=True)
class Lane:
    """One tenant of the three-tenant partition — a router set and the gate it
    mounts behind. Only the human web lane is session-gated, and that gate covers the served
    shell as well as the JSON API it reads; the other two cannot be gated, being respectively
    what *establishes* a session and what workers call over TCP where they cannot bounce.
    A runner's lane mounts under its runner's prefix, behind the dependency that binds the runner it names."""

    gate: Sequence[params.Depends]
    routers: tuple[APIRouter, ...]
    per_runner: bool = False

    def mount(self, app: FastAPI) -> None:
        dependencies = [*self.gate, Depends(bind_runner)] if self.per_runner else list(self.gate)
        prefix = RUNNER_ROUTE_PREFIX if self.per_runner else ""
        for router in self.routers:
            app.include_router(router, prefix=prefix, dependencies=dependencies)


_HUMAN_GATE = (Depends(require_human_api),)
# A host-root lane's requests resolve through the host's process scope; a runner's lane never does.
_HOST_REQUEST = (Depends(host_request),)

# The host's own routes, at the root. Ungated: liveness and the SSO bounce.
_HOST_UNGATED = (health_router, flags_router, readiness_router, auth_router)
# The host's human web lane: its own reads, the workspace prompts, and the one event stream.
_HOST_HUMAN = (
    host_settings_router,
    host_router,
    host_records_router,
    host_record_writes_router,
    host_runners_router,
    host_runner_writes_router,
    hub_token_router,
    workspace_prompt_router,
    host_floor_router,
    host_ticks_router,
    host_invariants_router,
    events_router,
)
# Each runner's ungated routes, in mount order: the worker hooks. `asks_router` is the one mixed router — its
# POST is ungated, its GET carries the human gate at the route.
_RUNNER_UNGATED = (
    heartbeat_router,
    session_end_router,
    asks_router,
    gate_decisions_router,
    attachments_router,
    git_commits_router,
    artifacts_router,
    history_router,
    chunk_asks_router,
    chunk_notes_router,
    work_items_router,
    garden_router,
    finding_router,
    scope_router,
    analytics_router,
    otlp_receiver_router,
)
# Each runner's human web lane: the panel's reads and writes of one runner, its own
# pause brake reachable with the hub down, and the pass-throughs proxied to the hub.
_RUNNER_HUMAN = (
    settings_router,
    chunk_detail_router,
    leases_router,
    invocation_usage_router,
    transcripts_router,
    usage_router,
    transcript_segments_router,
    selftests_router,
    fleet_summary_router,
    control_router,
    ticks_router,
    runner_floor_router,
    escalations_router,
    facts_router,
    takeovers_router,
    traces_router,
    harness_health_router,
    dashboard_router,
    requeues_router,
)


@contextlib.asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Set ``app.state.shutdown`` on the ASGI ``lifespan`` "shutdown" message — sent *after*
    uvicorn's own graceful-drain wait, so this is the only signal a composer without an
    early-shutdown wrapper gets."""
    try:
        yield
    finally:
        app.state.shutdown.set()
        for child in app.state.host_free_runners:
            child.close()
        if app.state.host_free is not None:
            app.state.host_free.close()


def runner_seams(
    config: RunnerConfig,
    *,
    clock: IClock,
    monotonic_clock: IMonotonicClock,
    process: LinuxProcessProbe,
    children: IChildProcesses,
    events: IRunnerEventPublisher | None = None,
    harnesses: IHarnessRegistry | None = None,
    runner_stores: RunnerStores | None = None,
    leases: LocalLeaseService | None = None,
    transcripts: TranscriptService | None = None,
    runner_status: RunnerStatusService | None = None,
    trace_status: LeaseTraceStatusReader | None = None,
    trace_replay: LeaseTraceReplay | None = None,
    takeover: TakeoverService | None = None,
    requeue: RequeueService | None = None,
    selftests: SelfTestService | None = None,
    harness_health: IReadHarnessHealth | None = None,
    attachments: AttachmentService | None = None,
    git_commit_declarations: GitCommitDeclarationService | None = None,
    asks: AskService | None = None,
    pause: PauseService | None = None,
    runner_floor_clears: RunnerFloorClearService | None = None,
    lease_liveness: LeaseLivenessService | None = None,
    lease_sessions: LeaseSessionService | None = None,
    hub_proxy_client: httpx2.Client | None = None,
    identity_verdict: ICurrentIdentityVerdict | None = None,
    identity_check: IIdentityOnContact | None = None,
    token_identity: ITokenIdentityReader | None = None,
    hub_token: ICurrentHubToken | None = None,
    binding: IRunnerBinding | None = None,
    identity: ICurrentRunnerIdentity | None = None,
    stepper: RunnerStepper | None = None,
    settings_reader: RunnerSettingsReader | None = None,
    settings_authoring: RunnerSettingsAuthoring | None = None,
    tracing: TracingSettings | None = None,
    tool_profile: IToolProfile | None = None,
) -> ServedRunner:
    """One runner an app built without a host root serves under :attr:`RunnerConfig.served_id()`, lending its child
    each collaborator handed here; a route over an absent one answers ``503``. ``identity_check`` and
    ``token_identity`` gate the hub proxy, which forwards ungated absent either. ``hub_token`` and ``tool_profile``
    default to ``config``'s."""
    read_stores = RunnerReadStores.of(runner_stores) if runner_stores is not None else None
    lent = BorrowedRunner(
        stores=read_stores,
        binding=binding,
        # The settings routes resolve these from the runner's child.
        settings_reader=settings_reader,
        settings_authoring=settings_authoring,
        stepper=stepper,
        config=config,
        # This default must **not** reach the network — pinned by
        # tests/unit/runner/test_pin_misc.py::test_the_default_hub_client_never_reaches_the_configured_hub_url
        hub_proxy_client=hub_proxy_client or hermetic_hub_proxy_client(),
        identity_check=identity_check,
        token_identity=token_identity,
        hub_token=hub_token,
        identity_verdict=identity_verdict,
        status=runner_status,
        environments=read_stores.environments if read_stores is not None else None,
        leases=leases,
        transcripts=transcripts,
        attachments=attachments,
        git_commit_declarations=git_commit_declarations,
        # Each single-concept over its own write seam and the clock, derived from `runner_stores` when not handed in.
        asks=asks or (ask_service(runner_stores.asks, clock, events) if runner_stores else None),
        lease_liveness=lease_liveness
        or (LeaseLivenessService(runner_stores.liveness, clock) if runner_stores else None),
        lease_sessions=lease_sessions or (LeaseSessionService(runner_stores.session, clock) if runner_stores else None),
        identity=identity,
        trace_status=trace_status,
        trace_replay=trace_replay,
        pause=pause or (pause_service(runner_stores.pause, clock, events) if runner_stores else None),
        floor_clears=runner_floor_clears
        or (floor_clear_service(runner_stores.usage_limits, config, clock) if runner_stores else None),
        takeover=takeover,
        requeue=requeue,
        # The adapter-drift canary: wired unconditionally regardless of `runner_stores` —
        # only `results` needs one, and stays `None` (no durable outcome) without it.
        selftests=selftests
        or selftest_service(
            children,
            process,
            clock,
            monotonic_clock,
            tool_profile or config.tool_env(tracing or TracingSettings.of(os.environ)),
            runner_stores.selftest_results if runner_stores is not None else None,
        ),
        harnesses=harnesses if harnesses is not None else HarnessRegistry({}),
        # The runner's own health diagnostics; absent, the route and dashboard refuse.
        harness_health=harness_health,
    )
    return ServedRunner(config.served_id(), config.name, lent, identity=identity)


def create_app(
    config: RunnerConfig,
    *,
    runners: Sequence[ServedRunner] | None = None,
    halted: Sequence[HaltedRunner] = (),
    workspaces: Sequence[ServedWorkspace] | None = None,
    subscriptions: Sequence[SubscriptionDeclaration] | Callable[[], Sequence[SubscriptionDeclaration]] | None = None,
    readiness: ReadinessService | None = None,
    harnesses: IHarnessRegistry | None = None,
    runner_stores: RunnerStores | None = None,
    host_stores: HostStores | None = None,
    hub_tokens: HubTokens | None = None,
    host_registration: ICurrentHostRegistration | None = None,
    host_identity: ICurrentHostIdentity | None = None,
    leases: LocalLeaseService | None = None,
    transcripts: TranscriptService | None = None,
    runner_status: RunnerStatusService | None = None,
    trace_status: LeaseTraceStatusReader | None = None,
    trace_replay: LeaseTraceReplay | None = None,
    telemetry_receiver: TelemetryReceiver | None = None,
    takeover: TakeoverService | None = None,
    requeue: RequeueService | None = None,
    selftests: SelfTestService | None = None,
    harness_health: IReadHarnessHealth | None = None,
    attachments: AttachmentService | None = None,
    git_commit_declarations: GitCommitDeclarationService | None = None,
    asks: AskService | None = None,
    pause: PauseService | None = None,
    lease_liveness: LeaseLivenessService | None = None,
    lease_sessions: LeaseSessionService | None = None,
    hub_http_client: httpx2.Client | None = None,
    hub_proxy_client: httpx2.Client | None = None,
    hub_retry_clock: IMonotonicClock | None = None,
    jti_cache: IJtiCache | None = None,
    events: EventBroker | None = None,
    clock: IClock | None = None,
    process: LinuxProcessProbe | None = None,
    children: IChildProcesses | None = None,
    monotonic_clock: IMonotonicClock | None = None,
    platform_tracing: IPlatformTracing | None = None,
    identity: ICurrentRunnerIdentity | None = None,
    identity_verdict: ICurrentIdentityVerdict | None = None,
    identity_check: IIdentityOnContact | None = None,
    token_identity: ITokenIdentityReader | None = None,
    hub_token: ICurrentHubToken | None = None,
    binding: IRunnerBinding | None = None,
    stepper: RunnerStepper | None = None,
    settings_reader: RunnerSettingsReader | None = None,
    settings_authoring: RunnerSettingsAuthoring | None = None,
    host_stepper: HostPassStepper | None = None,
    host_invariants: HostInvariantCheck | None = None,
    host_resolver: Resolver | None = None,
    flags: Flags | None = None,
    overrides: RegistryOverrides | None = None,
) -> FastAPI:
    """The host's app: its own routes at the root, and each of ``runners`` under its id, or a host of one from the
    collaborators :func:`runner_seams` lends; ``halted`` are the runners it holds unbuilt. A collaborator left absent
    answers its routes 503 — a store-free build reports ``ready=false``. Host routes resolve through
    ``host_resolver``, the host root's process scope, which then supplies the runners and every host-free collaborator
    instead, else through a host-free graph closed with the app, whose registrations ``overrides`` replaces.
    ``flags`` is the host-free graph's, required without a host root."""
    if host_resolver is not None and (
        runners
        or halted
        or workspaces is not None
        or subscriptions is not None
        or host_stores is not None
        or flags is not None
        or overrides is not None
        or any(
            each is not None
            for each in (
                hub_http_client,
                hub_retry_clock,
                jti_cache,
                identity,
                readiness,
                hub_tokens,
                host_registration,
                host_identity,
                host_invariants,
                events,
                telemetry_receiver,
                host_stepper,
            )
        )
    ):
        raise TypeError("an app over a host root takes its runners and host-free collaborators from it")
    log = get_logger("blizzard.runner")
    clock = clock or SystemClock()
    if runners is None and host_resolver is None:
        process = process or LinuxProcessProbe()
        # Real OS processes are waited on here, so real time — never `hub_retry_clock`, which tests make a manual clock.
        monotonic_clock = monotonic_clock or SystemMonotonicClock()
        children = children or SubprocessChildProcesses(monotonic_clock)
        runners = (
            runner_seams(
                config,
                clock=clock,
                monotonic_clock=monotonic_clock,
                process=process,
                children=children,
                events=RunnerEventPublisher.over(events, config.served_id()),
                harnesses=harnesses,
                runner_stores=runner_stores,
                leases=leases,
                transcripts=transcripts,
                runner_status=runner_status,
                trace_status=trace_status,
                trace_replay=trace_replay,
                takeover=takeover,
                requeue=requeue,
                selftests=selftests,
                harness_health=harness_health,
                attachments=attachments,
                git_commit_declarations=git_commit_declarations,
                asks=asks,
                pause=pause,
                lease_liveness=lease_liveness,
                lease_sessions=lease_sessions,
                hub_proxy_client=hub_proxy_client,
                identity_verdict=identity_verdict,
                identity_check=identity_check,
                token_identity=token_identity,
                hub_token=hub_token,
                binding=binding,
                identity=identity,
                stepper=stepper,
                settings_reader=settings_reader,
                settings_authoring=settings_authoring,
            ),
        )
    # No framework exporters: tests/component/test_apps.py::test_an_otlp_endpoint_installs_no_framework_exporters.
    app = FastAPI(
        title="blizzard-runner",
        version=__version__,
        lifespan=_lifespan,
        telemetry=platform_tracing.fastapi_telemetry(exclude=is_excluded)
        if platform_tracing is not None
        else DISABLED_TELEMETRY,
    )
    app.add_exception_handler(SuperuserRequired, superuser_required_response)
    # Set on shutdown by `_lifespan`; the stream route's live wait races it.
    app.state.shutdown = asyncio.Event()
    # The host-free graph this app owns, else `None` beside the host root's borrowed resolver.
    runners = runners or ()
    served_runners = HostRunnerRegistry(RunnerRegistry(tuple(runners), tuple(halted)))
    host_free = (
        _open_host_free(
            config,
            served_runners,
            clock=clock,
            readiness=readiness,
            host_invariants=host_invariants,
            hub_http_client=hub_http_client,
            hub_retry_clock=hub_retry_clock,
            jti_cache=jti_cache or (host_stores.jti_cache if host_stores is not None else None),
            identity=identity,
            host_registration=host_registration,
            host_identity=host_identity,
            workspaces=workspaces,
            subscriptions=subscriptions,
            hub_tokens=hub_tokens,
            host_stores=host_stores,
            events=events,
            telemetry_receiver=telemetry_receiver,
            flags=flags,
            host_stepper=host_stepper,
            overrides=overrides,
        )
        if host_resolver is None
        else None
    )
    app.state.host_free = host_free
    # A child for each runner the host-free graph serves, closed before it.
    app.state.host_free_runners = (
        tuple(_open_host_free_runner(host_free, served_runners, served) for served in runners)
        if host_free is not None
        else ()
    )
    resolver = host_free.resolver if host_free is not None else host_resolver
    assert resolver is not None
    app.state.host_resolver = resolver

    app.add_exception_handler(FlagOffError, refuse_flag_off)
    app.add_exception_handler(UpstreamRefusal, relay_upstream_refusal)
    app.add_exception_handler(ServiceAbsent, refuse_absent_service)
    app.add_exception_handler(ScopeClosed, refuse_closed_runner)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> Response:
        if request.url.path == "/api/host/clock":
            detail = [{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
            return JSONResponse(status_code=422, content={"detail": detail})
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(NeedsFederationBounce)
    def _bounce_to_login(_: Request, exc: NeedsFederationBounce) -> RedirectResponse:
        return RedirectResponse(f"/api/auth/login?return_to={quote(exc.return_to, safe='')}")

    # An excluded request (the worker heartbeat, an OTLP receiver path) makes no server span, and
    # none of its store reads may start a sampled root of their own either.
    if platform_tracing is not None:

        @app.middleware("http")
        async def _suppress_excluded(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
            if is_excluded(request.scope):
                with platform_tracing.suppressed():
                    return await call_next(request)
            return await call_next(request)

    # Every platform span a request under a runner's prefix opens is that runner's; one on the host's own routes
    # carries no runner identity.
    if platform_tracing is not None:
        app.add_middleware(
            _RunnerStampMiddleware, platform_tracing=platform_tracing, registry=resolver.get(HostRunnerRegistry)
        )

    # The served shell's half of the human web lane's gate — see :class:`Lane` — handed the sign-in values as the app
    # is built, so it resolves nothing on the event loop.
    web_gate = functools.partial(
        require_human_session,
        auth_mode=resolver.get(IHubAuthMode),
        federation=resolver.get(FederationSettings | None),
        secret=resolver.get(SessionSecret),
        clock=resolver.get(IClock),
    )

    @app.middleware("http")
    async def _gate_web_surface(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if not is_api_path(request.url.path):
            try:
                web_gate(request)
            except NeedsFederationBounce as exc:
                return RedirectResponse(f"/api/auth/login?return_to={quote(exc.return_to, safe='')}")
            except HTTPException as exc:
                # Raised inside an `http` middleware, an HTTPException skips FastAPI's handlers.
                return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)
        return await call_next(request)

    # API routers first, so the API always wins over the web mount at /.
    Lane(_HOST_REQUEST, _HOST_UNGATED).mount(app)
    Lane((*_HUMAN_GATE, *_HOST_REQUEST), _HOST_HUMAN).mount(app)
    if isinstance(clock, ControlledClock):
        # Mounted only on a fenced host (`bzh:injected-clock`); any other host has no such route and answers 404.
        Lane((*_HUMAN_GATE, *_HOST_REQUEST), (host_clock_router,)).mount(app)
    Lane((), _RUNNER_UNGATED, per_runner=True).mount(app)
    Lane(_HUMAN_GATE, _RUNNER_HUMAN, per_runner=True).mount(app)

    # The host-served web app: the human web lane the middleware above gates
    # — the only browser-facing surface this daemon serves.
    Frontend.embedded("runner", app_name="blizzard-runner", is_api_path=is_api_path).mount(app)
    install_schema_components(
        app, (*RUNNER_SCHEMA_COMPONENTS.models, SettingsProblem, RunnerProblem), RUNNER_SCHEMA_COMPONENTS.enums
    )

    log.info(
        "runner app created", db_url=config.db_url, readiness_wired=resolver.get(ReadinessService | None) is not None
    )
    return app


def _open_host_free(
    config: RunnerConfig,
    runners: HostRunnerRegistry,
    *,
    clock: IClock,
    readiness: ReadinessService | None,
    host_invariants: HostInvariantCheck | None,
    hub_http_client: httpx2.Client | None,
    hub_retry_clock: IMonotonicClock | None,
    jti_cache: IJtiCache | None,
    identity: ICurrentRunnerIdentity | None,
    host_registration: ICurrentHostRegistration | None,
    host_identity: ICurrentHostIdentity | None,
    workspaces: Sequence[ServedWorkspace] | None,
    subscriptions: Sequence[SubscriptionDeclaration] | Callable[[], Sequence[SubscriptionDeclaration]] | None,
    hub_tokens: HubTokens | None,
    host_stores: HostStores | None,
    events: EventBroker | None,
    telemetry_receiver: TelemetryReceiver | None,
    flags: Flags | None,
    host_stepper: HostPassStepper | None,
    overrides: RegistryOverrides | None,
) -> OwnedChild:
    """The host-free graph an app built without a host root serves from, over what it is handed."""
    if flags is None:
        raise TypeError("an app built without a host root takes its flags")
    fixed = (
        tuple(workspaces)
        if workspaces is not None
        else tuple(_served_workspace(workspace, None) for workspace in config.workspaces)
    )
    declared_subscriptions = (
        subscriptions
        if callable(subscriptions)
        else functools.partial(tuple, subscriptions if subscriptions is not None else config.subscriptions)
    )
    return open_host_free(
        config,
        runners,
        clock=clock,
        readiness=readiness,
        # The runner half of the invariant checker; absent, `GET /api/host/invariants` answers 503.
        host_invariants=host_invariants,
        # This default must **not** reach the network — pinned by
        # tests/unit/runner/test_pin_misc.py::test_the_default_hub_client_never_reaches_the_configured_hub_url
        hub_client=AppHubClient(
            hub_http_client
            or httpx2.Client(
                transport=httpx2.MockTransport(lambda _request: httpx2.Response(404)),
                # A fixed placeholder: `config.hub_url` may be empty or not a valid absolute
                # base, and every request here is answered locally by the transport above.
                base_url="http://runner-hub-client-hermetic-default.invalid",
            )
        ),
        retry_clock=hub_retry_clock or SystemMonotonicClock(),
        jti_cache=jti_cache,
        identity=identity,
        host_registration=host_registration,
        host_identity=host_identity,
        served_workspaces=HostServedWorkspaces(functools.partial(tuple, fixed)),
        declared_subscriptions=HostDeclaredSubscriptions(declared_subscriptions),
        # Each runner's sealed hub token, which the host's token route replaces; `None` on an app built without a host.
        hub_tokens=hub_tokens,
        # The host-scoped stores, narrowed for controllers the way each runner's are.
        host_stores=HostReadStores.of(host_stores) if host_stores is not None else None,
        # The SSE broker, `None` when no stream is wired, and the one telemetry receiver every runner shares.
        events=events,
        telemetry_receiver=telemetry_receiver,
        flags=flags,
        host_stepper=host_stepper,
        overrides=overrides,
    )


def _open_host_free_runner(host_free: OwnedChild, registry: HostRunnerRegistry, served: ServedRunner) -> OwnedChild:
    """``served``'s child beneath the host-free graph, lent what ``served`` carries, and served in its place."""
    assert served.lent is not None
    child = open_child(
        host_free,
        lifetime=Lifetime.RUNNER,
        owner=served.runner_id,
        values=ScopeValues((supply(port(BorrowedRunner), served.lent),)),
    )
    registry.serve(replace(served, child=child))
    return child


class _RunnerStampMiddleware:
    """Stamp a request under ``/runners/{runner_id}`` as that runner — read from the host's registry, so a runner the
    host does not serve stamps nothing: its own server span, which opens before any middleware runs, and every span
    it opens under that."""

    def __init__(self, app: ASGIApp, *, platform_tracing: IPlatformTracing, registry: HostRunnerRegistry) -> None:
        self.app = app
        self._platform_tracing = platform_tracing
        self._registry = registry

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        identity = _served_identity(scope, self._registry) if scope["type"] == "http" else None
        if identity is None:
            await self.app(scope, receive, send)
            return
        stamp = identity_stamp(identity)
        if stamped := stamp():
            annotate(stamped)
        with self._platform_tracing.stamping(stamp):
            await self.app(scope, receive, send)


def _served_identity(scope: Scope, registry: HostRunnerRegistry) -> ICurrentRunnerIdentity | None:
    parts = str(scope.get("path", "")).split("/", 3)
    if len(parts) < 3 or f"/{parts[1]}" != RUNNERS_SEGMENT:
        return None
    for served in registry.served:
        if served.runner_id == parts[2]:
            return served.identity
    return None


@dataclass(frozen=True)
class _WiredRunner:
    """One hosted runner's served entry and its stepper, whose in-flight pass quiescing waits out."""

    served: ServedRunner
    stepper: RunnerStepper

    def quiesce(self) -> None:
        self.stepper.quiesce()

    def close(self) -> None:
        """Quiesce this wiring's use of the stepper; the runner's child closes the stepper and the clients."""
        self.stepper.quiesce()


_wired_runner_conforms: type[IWiredRunner] = _WiredRunner


@dataclass(frozen=True)
class HostedApp:
    """The served app over one host graph, and the host's live runner set it serves.

    Closing releases the host root and an opened host it was handed; a caller's host process stays the caller's. Every
    host service is resolved from :attr:`root`'s process scope, and every runner service from its runner's child."""

    app: FastAPI
    #: The host's process scope and the runner children beneath it, which closing the app closes.
    root: HostRoot[_WiredRunner, ResumeMarking]
    #: How a runner is started on this app; the host's serve hands it the drivers and the operator's output.
    start: AppRunnerStart
    #: The opened host the app serves from, which closing the app closes; ``None`` over a caller's host process.
    opened: OpenedHost | None = None

    @property
    def runners(self) -> HostRunnerSet[_WiredRunner, ResumeMarking]:
        """Every live runner, its wiring and drivers; a runner added or retired while the host runs moves through
        it."""
        return self.root.runners

    @property
    def resumes(self) -> tuple[ResumeMarking, ...]:
        """One resume hook per live runner, in the host's runner order."""
        return tuple(live.resume for live in self.runners.live())

    @property
    def resume(self) -> ResumeMarking:
        """The sole runner's resume hook."""
        (resume,) = self.resumes
        return resume

    @property
    def steppers(self) -> tuple[RunnerStepper, ...]:
        """Each served runner's stepper, in the host's runner order."""
        return tuple(wired.stepper for wired in _served(self.runners))

    def close(self) -> None:
        (self.opened.close if self.opened is not None else self.root.close)()


def _served(runners: HostRunnerSet[_WiredRunner, ResumeMarking]) -> tuple[_WiredRunner, ...]:
    """Each live runner's wiring, for those served, in the host's runner order."""
    return tuple(live.wired for live in runners.live() if live.wired is not None)


def _log_startup_note(note: StartupNote) -> None:
    get_logger("blizzard.runner").info(note.event, runner_id=note.runner_id, count=note.count)


@dataclass
class AppRunnerStart:
    """How a runner is started on one app: its resume hooks and its wiring resolved from its child, its registry the
    app's, and — once the host serves — the drivers, scratch reconcile and operator output the host's serve hands
    it."""

    registry: HostRunnerRegistry
    drivers: Callable[[RunnerStepper], IRunnerDrivers] = lambda _stepper: NoDrivers()
    scratch: Callable[[str], None] = lambda _runner_id: None
    said: Callable[[StartupNote], None] = _log_startup_note

    def serving(
        self,
        *,
        drivers: Callable[[RunnerStepper], IRunnerDrivers],
        scratch: Callable[[str], None],
        said: Callable[[StartupNote], None],
    ) -> None:
        """Start each runner served from now on under ``drivers``, reconciling its scratch through ``scratch`` and
        telling the operator through ``said``."""
        self.drivers, self.scratch, self.said = drivers, scratch, said

    def resume(self, runner: RunnerProcess, child: OwnedChild | None) -> ResumeMarking:
        return _runner_child(runner, child, "its resume hooks need").resolver.get(ResumeMarking)

    def reconcile_scratch(self, runner_id: str) -> None:
        self.scratch(runner_id)

    def announce(self, note: StartupNote) -> None:
        self.said(note)

    def wire(self, runner: RunnerProcess, child: OwnedChild | None) -> _WiredRunner:
        return _wire_runner(runner, _runner_child(runner, child, "wiring needs"))

    def serve(self, runner: RunnerProcess, wired: _WiredRunner) -> None:
        self.registry.serve(wired.served)

    def withdraw(self, runner_id: str) -> None:
        self.registry.withdraw(runner_id)

    def halt(self, runner: HaltedRunner) -> None:
        self.registry.halt(runner)

    def drive(self, runner: RunnerProcess, wired: _WiredRunner) -> IRunnerDrivers:
        drivers = self.drivers(wired.stepper)
        drivers.start()
        return drivers


_runner_start_conforms: type[IRunnerStart[_WiredRunner, ResumeMarking]] = AppRunnerStart


def _runner_child(runner: RunnerProcess, child: OwnedChild | None, what: str) -> OwnedChild:
    if child is None:
        raise RuntimeError(f"runner {runner.runner_id}: {what} the runner's child")
    return child


def build_hosted_app(
    config: RunnerConfig,
    host: OpenedHost,
) -> HostedApp:
    """The served app over an opened ``host``, the host's own keys in ``config``: it serves from the host's root and
    each runner child opened beneath it, and closing the app closes ``host``. On a host whose store hosts its runners,
    the host tick reconciles its live runners against the store's hosted ones."""
    with contextlib.ExitStack() as startup:
        startup.callback(host.close)
        hosted = _wire_hosted_app(
            config,
            cast("HostRoot[_WiredRunner, ResumeMarking]", host.root),
            opened=tuple(zip(host.runners, host.children, strict=True)),
            opened_host=host,
            boot=(),
        )
        startup.pop_all()  # HostedApp.close releases the opened host.
        return hosted


def build_hosted_app_over_process(
    config: RunnerConfig,
    host: HostProcess,
    host_config: HostConfig,
    *,
    boot: Sequence[BuiltRunner] = (),
    compose: RunnerCompose | None = None,
) -> HostedApp:
    """The served app over a caller's ``host`` and its ``host_config``, the root opened here: each of ``boot`` is
    composed under ``compose`` as its child opens, a bad entry raising its ``ConfigError`` before anything serves.
    On a host whose store hosts its runners, the host tick reconciles its live runners against the store's hosted
    ones."""
    with contextlib.ExitStack() as startup:
        root = HostRoot[_WiredRunner, ResumeMarking].serving(host, host_config, compose=compose)
        startup.callback(root.close)
        hosted = _wire_hosted_app(config, root, opened=(), opened_host=None, boot=boot)
        startup.pop_all()  # HostedApp.close releases the root.
        return hosted


def _wire_hosted_app(
    config: RunnerConfig,
    root: HostRoot[_WiredRunner, ResumeMarking],
    *,
    opened: Sequence[tuple[RunnerProcess, OwnedChild]],
    opened_host: OpenedHost | None,
    boot: Sequence[BuiltRunner],
) -> HostedApp:
    """One app over ``root``'s host, whether it serves runners or none: each runner's routes mount under its own id,
    over its own child and its own authenticated hub clients; an app over no runner is the runnerless host. Each of
    ``opened`` is a runner whose child already opened beneath ``root``; each of ``boot`` opens its child there."""
    runners = root.runners
    resolver = root.owner.resolver
    start = AppRunnerStart(resolver.get(HostRunnerRegistry))
    with runners.reserve_batch([built.id for built in boot]) as claims:
        for graph, child in opened:
            _serve_at_boot(runners, start, graph, child)
        for built in boot:
            # Composed as the child opens: a bad entry raises, its child closed.
            _serve_at_boot(runners, start, *runners.open_composed(built, reservation=claims[built.id]))
    reconcile = cast(
        "HostRunnerReconcile[_WiredRunner, ResumeMarking] | None",
        resolver.get(HostRunnerReconcile[Any, Any] | None),
    )
    if reconcile is not None:
        reconcile.bind(start, runners)
    app = create_app(
        config,
        platform_tracing=resolver.get(IPlatformTracing),
        clock=resolver.get(IClock),
        host_resolver=resolver,
    )
    return HostedApp(app, root, start, opened_host)


def _serve_at_boot(
    runners: HostRunnerSet[_WiredRunner, ResumeMarking],
    start: AppRunnerStart,
    graph: RunnerProcess,
    child: OwnedChild,
) -> None:
    """Wire, place and serve one runner the host starts with; a failure closes its child, then its wiring."""
    with runners.starting() as admitted:
        if not admitted:
            raise RuntimeError(f"runner {graph.runner_id}: the host's runners are closed")
        runners.reserve_graph(graph, child)
        wired = None
        try:
            wired = start.wire(graph, child)
            runners.place(LiveRunner(graph, start.resume(graph, child), wired=wired, child=child))
        except BaseException as failure:
            close_after(functools.partial(runners.close_graph, graph, child), failure)
            if wired is not None:
                close_after(wired.close, failure)
            raise
        finally:
            runners.finish_boot(graph)
        start.serve(graph, wired)


#: A served runner's route services, built as it is wired so a bad entry fails its start, not a request.
_SERVED: tuple[Any, ...] = (
    IIdentityOnContact,
    ITokenIdentityReader,
    ICurrentHubToken,
    IReadHarnessHealth,
    LocalLeaseService,
    TranscriptService,
    RunnerStatusService,
    LeaseTraceStatusReader,
    TakeoverService,
    RequeueService,
    AttachmentService,
    GitCommitDeclarationService,
    AskService,
    PauseService,
    RunnerFloorClearService,
    LeaseLivenessService,
    LeaseSessionService,
    SelfTestService,
)


def _wire_runner(graph: RunnerProcess, child: OwnedChild) -> _WiredRunner:
    """``graph`` served under its id, its routes resolving from its child, which holds its own authenticated hub
    clients and builds every service the routes are served over as it is wired."""
    resolver = child.resolver
    # Entered before the stepper, so the child's reverse-order close quiesces the stepper first.
    resolver.get(ArchivedTranscriptClient)
    resolver.get(HubProxyClient)
    stepper = resolver.get(RunnerStepper)
    for key in _SERVED:
        resolver.get(key)
    served = ServedRunner(
        graph.runner_id, graph.config.name, None, child=child, built=resolver.get(BuiltRunner), identity=graph.identity
    )
    return _WiredRunner(served, stepper)


def _served_workspace(workspace: HostWorkspace, registry: IWorkspaces | None) -> ServedWorkspace:
    """``workspace`` as the host serves it: its pool from ``registry``, none without one."""
    provider = registry.provider(workspace.id) if registry is not None else None
    return ServedWorkspace(
        workspace_id=workspace.id,
        env_pool=provider.pool() if provider is not None else (),
        max_environments=workspace.max_environments,
    )


def create_app_for_export(flag_registry: FlagRegistry) -> FastAPI:
    """Build the app with throwaway config for OpenAPI export (no store, no dirs), its flags at ``flag_registry``'s
    defaults."""
    return create_app(
        RunnerConfig(root=Path("."), db_url="sqlite://"), flags=resolve_flags(flag_registry, "runner", {}).flags
    )
