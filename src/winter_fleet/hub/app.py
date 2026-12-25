"""Composition root — wire the hub and build its FastAPI app (``bzh:dependency-injection``).

The single place collaborators are constructed and injected. ``create_app`` builds
the app from resolved config and does **not** open the store, so store-free callers
build it without a migrated database; ``build_hosted_app`` is the ``host``
composition root that opens the store and wires every fleet seam."""

from __future__ import annotations

import asyncio
import contextlib
import os
import random
import sys
import time
from collections.abc import AsyncGenerator, Callable, Iterator, Mapping
from dataclasses import dataclass
from functools import partial

import httpx2
import structlog
from fastapi import APIRouter, Depends, FastAPI, Request, status
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import Connection, Engine
from starlette.exceptions import HTTPException
from starlette.routing import Route

from winter_fleet import __version__
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.flags import FlagOffError, FlagRegistry
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.platform_tracing.attributes import annotate
from winter_fleet.foundation.platform_tracing.handle import (
    DisabledPlatformTracing,
    IPlatformTracing,
)
from winter_fleet.foundation.registry.interface import ServiceAbsent
from winter_fleet.foundation.roles import collaborator
from winter_fleet.foundation.secrets.sealing import IRotatableKeyProvider
from winter_fleet.foundation.setting_names import SettingConflict, named_secret
from winter_fleet.foundation.store.readiness import ReadinessService
from winter_fleet.foundation.trace_attributes import CHUNK_ID
from winter_fleet.foundation.trace_export import otlp_trace_exporter
from winter_fleet.foundation.trace_export.settings import TracingSettings
from winter_fleet.foundation.web import Frontend, install_schema_components
from winter_fleet.hub.api import problems
from winter_fleet.hub.api.admin_events import router as admin_events_router
from winter_fleet.hub.api.admin_invariants import router as admin_invariants_router
from winter_fleet.hub.api.admin_settings import router as admin_settings_router
from winter_fleet.hub.api.admin_tenants import router as admin_tenants_router
from winter_fleet.hub.api.analytics import router as analytics_router
from winter_fleet.hub.api.auth import MachineCredentials, RunnerAuth
from winter_fleet.hub.api.auth_login import router as auth_login_router
from winter_fleet.hub.api.auth_session import refuse_closed_tenant, resolve_identity
from winter_fleet.hub.api.cadences import project_router as project_cadences_router
from winter_fleet.hub.api.cadences import router as cadences_router
from winter_fleet.hub.api.checks import check_validation_response
from winter_fleet.hub.api.checks import router as checks_router
from winter_fleet.hub.api.chunk_acts import router as chunk_acts_router
from winter_fleet.hub.api.chunk_dependencies import router as chunk_dependencies_router
from winter_fleet.hub.api.chunks import router as chunks_router
from winter_fleet.hub.api.clock import ClockControlLock, ClockControls
from winter_fleet.hub.api.config import install_config_request_schemas
from winter_fleet.hub.api.config import router as config_router
from winter_fleet.hub.api.credentials import router as credentials_router
from winter_fleet.hub.api.decisions import router as decisions_router
from winter_fleet.hub.api.egress import router as egress_router
from winter_fleet.hub.api.env_timeline import router as env_timeline_router
from winter_fleet.hub.api.events import router as events_router
from winter_fleet.hub.api.findings import project_router as project_findings_router
from winter_fleet.hub.api.findings import router as findings_router
from winter_fleet.hub.api.flag_guard import refuse_flag_off
from winter_fleet.hub.api.flags import router as flags_router
from winter_fleet.hub.api.fleet import claim_router as fleet_claim_router
from winter_fleet.hub.api.fleet import router as fleet_router
from winter_fleet.hub.api.fleet_host import router as fleet_host_router
from winter_fleet.hub.api.fleet_identity import router as fleet_identity_router
from winter_fleet.hub.api.fleet_sign_ins import router as fleet_sign_ins_router
from winter_fleet.hub.api.flow_submissions import router as flow_submissions_router
from winter_fleet.hub.api.flows import router as flows_router
from winter_fleet.hub.api.forges import router as forges_router
from winter_fleet.hub.api.garden_proposals import project_router as project_garden_proposals_router
from winter_fleet.hub.api.garden_proposals import router as garden_proposals_router
from winter_fleet.hub.api.garden_runs import project_router as project_garden_runs_router
from winter_fleet.hub.api.garden_runs import router as garden_runs_router
from winter_fleet.hub.api.graphs import router as graphs_router
from winter_fleet.hub.api.health import router as health_router
from winter_fleet.hub.api.hosts import router as hosts_router
from winter_fleet.hub.api.hub_admins import router as hub_admins_router
from winter_fleet.hub.api.idp import router as idp_router
from winter_fleet.hub.api.invitations import router as invitations_router
from winter_fleet.hub.api.marks import router as marks_router
from winter_fleet.hub.api.me import router as me_router
from winter_fleet.hub.api.members import grants_router as member_grants_router
from winter_fleet.hub.api.members import refuse_membership_role
from winter_fleet.hub.api.members import router as members_router
from winter_fleet.hub.api.openapi_problems import install_problem_responses
from winter_fleet.hub.api.problem_exceptions import problem_http_exception
from winter_fleet.hub.api.problem_rendering import declared_problem_response
from winter_fleet.hub.api.problems_admin import settings_invalid_problem
from winter_fleet.hub.api.project_params import refuse_project_required
from winter_fleet.hub.api.projects import router as projects_router
from winter_fleet.hub.api.questions import router as questions_router
from winter_fleet.hub.api.queue import router as queue_router
from winter_fleet.hub.api.readiness import router as readiness_router
from winter_fleet.hub.api.repositories import router as repositories_router
from winter_fleet.hub.api.request_config import config_for_request, request_config_services
from winter_fleet.hub.api.resolution import process_request, refuse_absent_service
from winter_fleet.hub.api.routines import project_router as project_routines_router
from winter_fleet.hub.api.routines import router as routines_router
from winter_fleet.hub.api.runners import router as runners_router
from winter_fleet.hub.api.scopes import project_router as project_scopes_router
from winter_fleet.hub.api.scopes import router as scopes_router
from winter_fleet.hub.api.secrets import router as secrets_router
from winter_fleet.hub.api.secrets import sanitized_validation_response
from winter_fleet.hub.api.settings import router as settings_router
from winter_fleet.hub.api.spend import router as spend_router
from winter_fleet.hub.api.subscriptions import router as subscriptions_router
from winter_fleet.hub.api.sweeps import admin_router as admin_sweeps_router
from winter_fleet.hub.api.sweeps import router as sweeps_router
from winter_fleet.hub.api.test_flow_control import flow_control_router
from winter_fleet.hub.api.trace_continuation import PrincipalCheck, TraceGatedFastAPI, principal_check
from winter_fleet.hub.api.traces import router as traces_router
from winter_fleet.hub.api.transcripts import router as transcripts_router
from winter_fleet.hub.api.urgencies import router as urgencies_router
from winter_fleet.hub.api.users import router as users_router
from winter_fleet.hub.api.verbs import router as verbs_router
from winter_fleet.hub.api.version_window import HubVersionWindow
from winter_fleet.hub.api.work_item_reads import router as work_item_reads_router
from winter_fleet.hub.api.work_source_params import refuse_built_in_work_source
from winter_fleet.hub.api.work_sources import router as work_sources_router
from winter_fleet.hub.auth.bootstrap import Superuser
from winter_fleet.hub.auth.identities import IReadIdentityRepository
from winter_fleet.hub.auth.memberships import MembershipRoleRefused
from winter_fleet.hub.auth.oauth.registry import IOAuthProviderRegistry
from winter_fleet.hub.auth.service import AuthService
from winter_fleet.hub.auth.sessions import IReadSessionRepository
from winter_fleet.hub.auth.signing import SigningKeyService
from winter_fleet.hub.auth.throttle import LiveIpThrottle
from winter_fleet.hub.composition import (
    HubSettingsGraph,
    build_egress_boot,
    build_flow_driver,
    build_system_clock,
)
from winter_fleet.hub.config import (
    AUTH_MODE_NONE,
    ConfigError,
    HubConfig,
    legacy_keys_from_document,
    read_legacy_keys,
)
from winter_fleet.hub.delivery.action_loop import ActionLoop
from winter_fleet.hub.delivery.action_registry import build_hub_actions
from winter_fleet.hub.delivery.flow_driver import FlowDriver
from winter_fleet.hub.domain.config.carry_over import LegacyStart, LegacyStartRefused
from winter_fleet.hub.domain.config.forge_check import ForgeCheck
from winter_fleet.hub.domain.config.oauth_providers import ProvidersOrphaned, require_providers_configured
from winter_fleet.hub.domain.config.secrets import KeysUncovered, require_keys_covered
from winter_fleet.hub.domain.config.work_sources import BuiltInWorkSource
from winter_fleet.hub.domain.delivery.reconcile import FlowLineReconciler
from winter_fleet.hub.domain.observability.egress.boot import EgressBoot, EgressPathKey
from winter_fleet.hub.domain.observability.egress.config import EgressConfig
from winter_fleet.hub.domain.observability.egress.event_rows import missing_key_reason
from winter_fleet.hub.domain.observability.hub_events import HubEventLogService
from winter_fleet.hub.domain.observability.tracing.attributes import (
    INSTRUMENTATION_SCOPE,
    INSTRUMENTATION_SCOPE_VERSION,
    resource_attributes,
)
from winter_fleet.hub.domain.projects.model import ProjectRequired
from winter_fleet.hub.domain.runners.host import HostRetired
from winter_fleet.hub.domain.runners.registration import RunnerRetired
from winter_fleet.hub.domain.runners.version_window import VersionWindow
from winter_fleet.hub.domain.sweeps.locks import SweepInProgress
from winter_fleet.hub.domain.sweeps.names import SweepMode, SweepName
from winter_fleet.hub.domain.sweeps.roster import SweepRoster
from winter_fleet.hub.layout import remove_retired_workdirs
from winter_fleet.hub.process_root import HubProcess, open_store_backed, open_store_free
from winter_fleet.hub.secrets import ENV_SECRET_KEY, ENV_SECRET_KEY_PREVIOUS
from winter_fleet.hub.settings.pass_config import bind_pass_config
from winter_fleet.hub.settings.service import HubSettingsAuthoring
from winter_fleet.hub.settings.source import HubConfigSource
from winter_fleet.hub.store.errors import HubStoreConnections, HubStoreError
from winter_fleet.hub.store.forge_check_reads import read_forge_addresses
from winter_fleet.hub.store.internal.config_import_store import ConfigImportStore
from winter_fleet.hub.store.internal.secret_store import SecretStore
from winter_fleet.hub.tenancy import TenantClosed, UnknownTenant
from winter_fleet.wire.components import HUB_SCHEMA_COMPONENTS

#: How long the hub's shutdown waits for buffered platform spans to leave.
PLATFORM_TRACING_SHUTDOWN_SECONDS = 3.0

# A failed read cannot tell us the current interval. Retry independently of the boot timer.
_SWEEP_SETTINGS_RETRY_SECONDS = 1


def _timer_seconds(seconds: float) -> float:
    """Saturate integer settings beyond the float clock's horizon before jitter or timeout arithmetic."""
    return min(seconds, sys.float_info.max)


@collaborator
@dataclass(frozen=True)
class Sweep:
    """One sweep's timed passes, stepped once per interval until shutdown (``bzh:steppable-loop``).
    ``reconciler`` is the roster's locked pass over every tenant for ``config_name``. The first pass runs
    immediately, unjittered; ``jitter_seconds`` offsets only the second pass, so sibling sweeps synchronize
    once at boot then decorrelate for good. ``timer`` is the injectable monotonic clock ``run`` measures
    each pass's elapsed time with."""

    config_name: SweepName
    reconciler: Callable[[], object]
    interval_seconds: int
    shutdown: asyncio.Event
    jitter_seconds: float | None = None
    timer: Callable[[], float] = time.monotonic
    live_interval: Callable[[], int] | None = None
    subscribe: Callable[[Callable[[frozenset[str]], None]], Callable[[], None]] | None = None
    interval_key: str | None = None
    pass_config: Callable[[], HubConfig] | None = None

    @classmethod
    def all(cls, app: FastAPI) -> Iterator[Sweep]:
        """One timed sweep per sweep the process's roster holds, none for a ``stepped`` one, and none on the
        store-free app, whose graph declares no roster. Each pass opens its ``sweep <name>`` root on the app's
        platform tracer. Each sweep's jitter is drawn uniformly from ``[0, interval_seconds)`` so their recurring
        cadence decorrelates from its second pass on."""
        resolver = app.state.hub_process.resolver
        try:
            roster = resolver.get(SweepRoster)
        except ServiceAbsent:
            return
        config = resolver.get(HubConfig)
        tracer = app.state.platform_tracing.tracer
        settings = resolver.get(HubSettingsAuthoring | None)
        # A hub holding a settings graph reads each pass's config, and each live interval, from its live config source.
        source: HubConfigSource | None = resolver.get(HubConfigSource) if settings is not None else None
        for name in roster.names():
            if config.sweeps.of(name) is SweepMode.STEPPED:
                continue
            interval = _sweep_interval(name, config)
            interval_key = {
                SweepName.FORGE_STATUS: "annotation_interval_seconds",
                **{sweep: f"sweeps.{sweep}.interval_seconds" for sweep in config.sweep_intervals},
                SweepName.TRACE_EXPORT: "tracing.sweep_seconds",
                SweepName.EGRESS: "egress.sweep_seconds",
            }.get(name)
            yield cls(
                name,
                partial(roster.pass_every_tenant, name, tracer),
                interval,
                app.state.shutdown,
                jitter_seconds=random.uniform(0, _timer_seconds(interval)),
                live_interval=(
                    partial(_live_sweep_interval, name, source) if source is not None and interval_key else None
                ),
                subscribe=settings.subscribe if settings is not None and interval_key else None,
                interval_key=interval_key,
                pass_config=(source.resolved if source is not None else None),
            )

    @property
    def logger_name(self) -> str:
        return self.config_name.logger_name

    @property
    def name(self) -> str:
        """The sweep's own name — the last segment of its logger name."""
        return self.config_name.logger_segment

    async def _wait(self, timeout: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.shutdown.wait(), timeout=_timer_seconds(timeout))

    async def run(self) -> None:
        """Run a pass immediately, then after ``jitter_seconds`` (default: plain ``interval_seconds``),
        then every ``interval_seconds`` after that, until shutdown. Every wait races ``shutdown``. A pass
        that finds its sweep's lock held is skipped for the interval. Every pass logs its elapsed time; an
        overrun logs a warning naming this sweep."""
        log = get_logger(self.logger_name)
        first = True
        wake = asyncio.Event()
        loop = asyncio.get_running_loop()

        def changed(keys: frozenset[str]) -> None:
            if self.interval_key in keys:
                loop.call_soon_threadsafe(wake.set)

        unsubscribe = self.subscribe(changed) if self.subscribe is not None else lambda: None
        try:
            await self._run_passes(log, wake, first)
        finally:
            unsubscribe()

    async def _run_passes(self, log: structlog.stdlib.BoundLogger, wake: asyncio.Event, first: bool) -> None:
        # A single interval is captured for each pass and its overrun warning.
        while not self.shutdown.is_set():
            try:
                config = self.pass_config() if self.pass_config is not None else None
                interval = (
                    _sweep_interval(self.config_name, config)
                    if config is not None and self.interval_key is not None
                    else self.live_interval()
                    if self.live_interval is not None
                    else self.interval_seconds
                )
            except Exception as exc:
                if not isinstance(exc, HubStoreError):
                    log.exception("sweep settings read failed")
                shutdown = asyncio.create_task(self.shutdown.wait())
                changed = asyncio.create_task(wake.wait())
                try:
                    done, _ = await asyncio.wait(
                        (shutdown, changed),
                        timeout=_SWEEP_SETTINGS_RETRY_SECONDS,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if changed in done:
                        wake.clear()
                finally:
                    shutdown.cancel()
                    changed.cancel()
                    await asyncio.gather(shutdown, changed, return_exceptions=True)
                continue
            started = self.timer()
            try:
                with bind_pass_config(config) if config is not None else contextlib.nullcontext():
                    await asyncio.to_thread(self.reconciler)
            except SweepInProgress:
                log.info("sweep pass skipped", reason="in progress")
            else:
                elapsed = self.timer() - started
                log.info("sweep pass completed", elapsed_seconds=elapsed)
                if elapsed > interval:
                    log.warning(
                        "sweep pass exceeded its own interval",
                        sweep=self.logger_name,
                        elapsed_seconds=elapsed,
                        interval_seconds=interval,
                    )
            delay = self.jitter_seconds if first and self.jitter_seconds is not None else interval
            if self.live_interval is None:
                await self._wait(delay)
                first = False
                continue
            wait_started = self.timer()
            retry_read = False
            while not self.shutdown.is_set():
                if wake.is_set():
                    wake.clear()
                    try:
                        delay = self.live_interval() if self.live_interval is not None else interval
                        retry_read = False
                    except Exception as exc:
                        if not isinstance(exc, HubStoreError):
                            log.exception("sweep settings read failed")
                        retry_read = True
                remaining = _timer_seconds(delay) - (self.timer() - wait_started)
                if remaining <= 0:
                    break
                shutdown = asyncio.create_task(self.shutdown.wait())
                changed = asyncio.create_task(wake.wait())
                try:
                    done, _ = await asyncio.wait(
                        (shutdown, changed),
                        timeout=min(remaining, _SWEEP_SETTINGS_RETRY_SECONDS) if retry_read else remaining,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if not done:
                        if not retry_read:
                            break
                        wake.set()
                finally:
                    shutdown.cancel()
                    changed.cancel()
                    await asyncio.gather(shutdown, changed, return_exceptions=True)
            first = False


def _live_sweep_interval(name: SweepName, source: HubConfigSource) -> int:
    return _sweep_interval(name, source.resolved())


def _sweep_interval(name: SweepName, config: HubConfig) -> int:
    """``name``'s timer interval in seconds."""
    match name:
        case SweepName.FORGE_STATUS:
            return config.annotation_interval_seconds
        case SweepName.TRACE_EXPORT:
            return config.tracing.sweep_seconds
        case SweepName.EGRESS:
            return config.egress.sweep_seconds
        case SweepName.EVENT_DERIVATION | SweepName.CLOSE_DRAIN | SweepName.TENANT_TEARDOWN | SweepName.CADENCE:
            return config.sweep_intervals[name]


def _refuse_retired_runner(request: Request, exc: Exception) -> JSONResponse:
    """Map the domain's :class:`RunnerRetired` to a 403 carrying its message."""
    assert isinstance(exc, RunnerRetired)
    declared = declared_problem_response(request, problems.runner_retired_problem(exc, instance=request.url.path))
    return declared or JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"detail": str(exc)})


def _refuse_retired_host(request: Request, exc: Exception) -> JSONResponse:
    """Map the domain's :class:`HostRetired` to a 403 carrying its message."""
    assert isinstance(exc, HostRetired)
    declared = declared_problem_response(request, problems.host_retired_problem(exc, instance=request.url.path))
    return declared or JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"detail": str(exc)})


def _log_unhandled_request_error(request: Request, exc: Exception) -> PlainTextResponse:
    """Write the one JSON line for an exception no handler maps, tagged with the tenant the request
    resolved (read from ``request.state``, so it holds whichever context this runs in), then answer
    the ``500`` Starlette's server-error middleware answers when no handler exists.

    The traceback lands in ``exception`` (``format_exc_info``'s field), so the class is named in ``exception_class``;
    nothing downstream reads the class by another name."""
    tenant = getattr(request.state, "tenant_id", None)
    get_logger("winter_fleet.hub").error(
        "unhandled request error",
        **({} if tenant is None else {"tenant_id": tenant}),
        method=request.method,
        path=request.url.path,
        exception_class=type(exc).__qualname__,
        exc_info=exc,
    )
    return PlainTextResponse("Internal Server Error", status_code=status.HTTP_500_INTERNAL_SERVER_ERROR)


def _forge_check(conn: Connection) -> ForgeCheck:
    return ForgeCheck.of(read_forge_addresses(conn))


def warn_forge_refusals(engine: Engine) -> None:
    """Log one warning per record set the forge migration would refuse, for the operator reading the startup log. A
    pre-flight aid only: a failure to read is itself a warning, and nothing here stops the hub starting."""
    log = get_logger("winter_fleet.hub.forge_check")
    try:
        with engine.connect() as conn:
            check = _forge_check(conn)
    except Exception as exc:  # the check never stops startup
        log.warning("forge pre-flight check could not run", error=str(exc))
        return
    for tenant in check.tenants:
        for refusal in tenant.refusals:
            log.warning(
                "forge migration would refuse records",
                tenant_id=tenant.tenant_id,
                tenant=tenant.tenant_name,
                case=refusal.case.value,
                subject=refusal.subject,
                slugs=list(refusal.slugs),
                reason=refusal.reason,
            )


async def _validation_error(request: Request, exc: Exception) -> JSONResponse:
    """The framework's 422, unless :func:`sanitized_validation_response` answers instead."""
    assert isinstance(exc, RequestValidationError)
    if "checks" in getattr(request.scope.get("route"), "tags", ()) and (
        response := check_validation_response(request, exc)
    ):
        return response
    if (request.method, request.url.path) in {
        ("PATCH", "/api/admin/settings"),
        ("POST", "/api/admin/settings/apply"),
    }:
        response = declared_problem_response(
            request, settings_invalid_problem("Invalid settings request", {}, instance=request.url.path)
        )
        assert response is not None
        return response
    if request.url.path == "/api/admin/clock":
        detail = [{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": detail})
    return sanitized_validation_response(request, exc) or await request_validation_exception_handler(request, exc)


def _annotate_chunk(request: Request) -> None:
    """Stamp ``blizzard.chunk.id`` on the request's span from a ``chunk_id`` path parameter."""
    chunk_id = request.path_params.get("chunk_id")
    if chunk_id is not None:
        annotate({CHUNK_ID: str(chunk_id)})


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Set ``app.state.shutdown`` on the ASGI ``lifespan`` "shutdown" message
    and drive the sweeps across the app's lifetime (pinned:
    ``tests/unit/hub/test_annotation_loop.py::test_lifespan_starts_the_event_derivation_loop_unconditionally``)."""
    process: HubProcess = app.state.hub_process
    # The store-free graph declares no action loop: nothing it serves takes a pass.
    action_loop = _resolved_or_none(process, ActionLoop)
    async with contextlib.AsyncExitStack() as cleanup:
        hosted_cleanup: contextlib.ExitStack | None = getattr(app.state, "hosted_cleanup", None)
        if hosted_cleanup is not None:
            # The process close stops the action loop after the tenant scopes close their configured clients on it.
            cleanup.callback(hosted_cleanup.close)
        elif action_loop is not None:
            # A process lent to the app stays open; only its tenant scopes, and then the loop, are closed.
            cleanup.callback(action_loop.stop)
            cleanup.callback(process.tenants.close)
        else:
            cleanup.callback(process.close)
        try:
            if action_loop is not None:
                action_loop.start()
            for sweep in Sweep.all(app):
                task = asyncio.create_task(sweep.run())
                cleanup.push_async_callback(_wait_for_task, task)
            flow_driver: FlowDriver | None = app.state.flow_driver
            if flow_driver is not None:
                task = asyncio.create_task(flow_driver.run(app.state.shutdown))
                cleanup.push_async_callback(_wait_for_task, task)
            yield
        finally:
            app.state.shutdown.set()


async def _wait_for_task(task: asyncio.Task[None]) -> None:
    await task


def _resolved_or_none[T](process: HubProcess, dependency_type: type[T]) -> T | None:
    """``process``'s ``dependency_type``, or ``None`` where its graph declares it absent — the store-free graph."""
    try:
        return process.resolver.get(dependency_type)
    except ServiceAbsent:
        return None


async def _bind_request_config(
    request: Request, services: tuple[HubConfigSource, LiveIpThrottle | None] = Depends(request_config_services)
) -> AsyncGenerator[None, None]:
    source, throttle = services
    if throttle is None:
        with bind_pass_config(config_for_request(request, source)):
            yield
        return

    def read_config() -> tuple[HubConfig, tuple[bool, int, float]]:
        config = config_for_request(request, source)
        login = config.auth.login_throttle
        return config, (login.enabled, login.capacity, login.refill_seconds)

    with throttle.capture(read_config) as (config, generation):
        request.state.auth_throttle_generation = generation
        with bind_pass_config(config):
            yield


def trace_principal_check(process: HubProcess, config: HubConfig) -> PrincipalCheck:
    """Assemble the pre-routing checker from this process's canonical collaborators."""
    resolver = process.resolver
    machine = resolver.get(MachineCredentials)
    sessions = resolver.get(IReadSessionRepository | None)
    auth = resolver.get(AuthService | None)
    return principal_check(
        lambda request: RunnerAuth(request, machine).principal is not None,
        lambda request: resolve_identity(request, sessions, auth, config) is not None,
        none_mode=config.auth.mode == AUTH_MODE_NONE,
    )


def create_app(
    config: HubConfig,
    *,
    process: HubProcess | None = None,
    platform_tracing: IPlatformTracing | None = None,
    test_flow_router: APIRouter | None = None,
    controlled_clock_router: APIRouter | None = None,
) -> FastAPI:
    """Build a fully wired hub app from resolved config.

    Without a ``process`` the app opens the store-free one, which ``lifespan`` closes. ``platform_tracing`` is off
    unless the composition root passes one."""
    log = get_logger("winter_fleet.hub")

    platform_tracing = platform_tracing or DisabledPlatformTracing()
    # No framework exporters: tests/component/test_apps.py::test_an_otlp_endpoint_installs_no_framework_exporters.
    app = TraceGatedFastAPI(
        title="blizzard-hub",
        version=__version__,
        lifespan=lifespan,
        telemetry=platform_tracing.fastapi_telemetry(),
        platform_tracing=platform_tracing,
        dependencies=[Depends(process_request), Depends(_annotate_chunk), Depends(_bind_request_config)],
    )
    app.state.platform_tracing = platform_tracing
    # The store-backed process the composition root opened, else the store-free one, which lifespan closes.
    app.state.hub_process = (
        process
        if process is not None
        else open_store_free(
            clock=build_system_clock(),
            config=config,
            platform_tracing=platform_tracing,
            environ=os.environ,
            actions=build_hub_actions(os.environ),
        )
    )
    app.principal_check = trace_principal_check(app.state.hub_process, config)
    if process is not None:
        # Resolved at build, so a disabled login throttle warns at hub start, not on the first request.
        process.resolver.get(LiveIpThrottle)
    # Set on shutdown by ``lifespan``; every SSE stream races it.
    app.state.shutdown = asyncio.Event()
    # The hosted hub's flow driver, set by ``build_hosted_app`` alone; ``lifespan`` runs it beside the sweeps.
    app.state.flow_driver = None

    app.add_exception_handler(RunnerRetired, _refuse_retired_runner)
    app.add_exception_handler(HostRetired, _refuse_retired_host)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(HTTPException, problem_http_exception)
    app.add_exception_handler(TenantClosed, refuse_closed_tenant)
    app.add_exception_handler(UnknownTenant, refuse_closed_tenant)
    app.add_exception_handler(ServiceAbsent, refuse_absent_service)
    app.add_exception_handler(ProjectRequired, refuse_project_required)
    app.add_exception_handler(MembershipRoleRefused, refuse_membership_role)
    app.add_exception_handler(BuiltInWorkSource, refuse_built_in_work_source)
    app.add_exception_handler(FlagOffError, refuse_flag_off)
    app.add_exception_handler(Exception, _log_unhandled_request_error)

    # API routers first, so /api/* always wins over the web mount at /.
    app.include_router(health_router)
    app.include_router(flags_router)
    app.include_router(readiness_router)
    app.include_router(me_router)
    app.include_router(auth_login_router)
    app.include_router(idp_router)
    app.include_router(events_router)
    app.include_router(graphs_router)
    app.include_router(marks_router)
    app.include_router(scopes_router)
    app.include_router(secrets_router)
    app.include_router(config_router)
    app.include_router(routines_router)
    app.include_router(cadences_router)
    app.include_router(findings_router)
    app.include_router(garden_proposals_router)
    app.include_router(garden_runs_router)
    app.include_router(chunks_router)
    app.include_router(work_item_reads_router)
    app.include_router(flows_router)
    app.include_router(chunk_acts_router)
    app.include_router(chunk_dependencies_router)
    app.include_router(decisions_router)
    app.include_router(queue_router)
    app.include_router(questions_router)
    app.include_router(runners_router)
    app.include_router(hosts_router)
    app.include_router(subscriptions_router)
    app.include_router(spend_router)
    app.include_router(verbs_router)
    app.include_router(env_timeline_router)
    app.include_router(users_router)
    app.include_router(members_router)
    app.include_router(member_grants_router)
    app.include_router(hub_admins_router)
    app.include_router(invitations_router)
    app.include_router(transcripts_router)
    app.include_router(flow_submissions_router)
    app.include_router(analytics_router)
    app.include_router(traces_router)
    app.include_router(egress_router)
    app.include_router(admin_tenants_router)
    app.include_router(admin_events_router)
    app.include_router(admin_settings_router)
    app.include_router(admin_invariants_router)
    app.include_router(sweeps_router)
    app.include_router(admin_sweeps_router)
    if test_flow_router is not None:
        app.include_router(test_flow_router)
    if controlled_clock_router is not None:
        app.include_router(controlled_clock_router)
    app.include_router(work_sources_router)
    app.include_router(repositories_router)
    app.include_router(checks_router)
    app.include_router(forges_router)
    app.include_router(credentials_router)
    app.include_router(urgencies_router)
    app.include_router(settings_router)
    app.include_router(projects_router)
    # A project's gardening, nested under `/api/projects/{project}` after the project routes themselves.
    app.include_router(project_scopes_router)
    app.include_router(project_routines_router)
    app.include_router(project_cadences_router)
    app.include_router(project_findings_router)
    app.include_router(project_garden_proposals_router)
    app.include_router(project_garden_runs_router)
    # Outside the fleet gate — pinned:
    # `tests/component/hub/api/test_fleet_identity.py::test_no_token_is_refused_as_missing`.
    app.include_router(fleet_identity_router)
    # The runner-authenticated fleet router; see `src/winter_fleet/hub/api/fleet.py`.
    app.include_router(fleet_host_router)
    # Either machine credential reaches it; see `src/winter_fleet/hub/api/fleet_sign_ins.py`.
    app.include_router(fleet_sign_ins_router)
    app.include_router(fleet_router)
    # The claim route is the other `/api/fleet` path outside that gate's retirement refusal.
    app.include_router(fleet_claim_router)

    async def missing_test_control(request: Request) -> JSONResponse:
        return JSONResponse({"detail": "Not Found"}, status_code=404)

    app.router.routes.extend(
        Route(path, missing_test_control, methods=["GET", "POST"])
        for path in ("/api/admin/clock", "/api/admin/test-flow", "/api/admin/test-flow/{path:path}")
    )
    Frontend.embedded("hub", app_name="Winter Fleet hub").mount(app)
    install_schema_components(app, HUB_SCHEMA_COMPONENTS.models, HUB_SCHEMA_COMPONENTS.enums)
    install_problem_responses(app)
    install_config_request_schemas(app)

    log.info("hub app created", db_url=config.db_url, store_backed=process is not None)
    return app


def build_hosted_app(
    config: HubConfig,
    *,
    engine: Engine,
    connections: HubStoreConnections,
    platform_tracing: IPlatformTracing,
    oauth_http_client: httpx2.Client | None = None,
    version_window: VersionWindow,
    settings: HubSettingsGraph | None = None,
    clock: IClock,
    environ: Mapping[str, str],
) -> FastAPI:
    """The ``host`` composition root: wire every fleet seam over caller-owned resources.

    The engine and tracing handle are borrowed; outbound clients are instrumented through the handle.
    ``oauth_http_client`` replaces the OAuth providers' client, and is never closed here.
    ``version_window`` judges each registering runner's version; ``clock`` and ``environ`` are the command's own."""
    with contextlib.ExitStack() as cleanup:
        tracing = TracingSettings.of(environ)

        process = open_store_backed(
            connections,
            clock=clock,
            actions=build_hub_actions(environ),
            settings=settings,
            versions=HubVersionWindow(__version__, version_window),
            config=config,
            platform_tracing=platform_tracing,
            environ=environ,
            oauth_http_client=oauth_http_client,
            # No exporter is built unless OpenTelemetry's own variables enable tracing.
            trace_exporter=(
                otlp_trace_exporter(
                    resource_attributes(environ, __version__),
                    scope=INSTRUMENTATION_SCOPE,
                    scope_version=INSTRUMENTATION_SCOPE_VERSION,
                )
                if tracing.enabled()
                else None
            ),
            tracing=tracing,
            egress_boot=build_egress_boot(config.egress, _egress_path_key(config.egress, environ)),
        )
        # The hosted resources' one cleanup: the tenant scopes close their configured clients on the running action
        # loop, then the process scope stops the loop; the engine, tracing and settings stay borrowed from `hub host`.
        cleanup.callback(process.close)
        resolver = process.resolver
        # Resolved now: the container builds lazily, and only a resolved resource is finalized on close.
        resolver.get(ActionLoop)
        readiness = resolver.get(ReadinessService)
        expected = readiness.expected_revision
        # Minted here on first start when no key source exists yet.
        secret_keys = process.resolver.get(IRotatableKeyProvider)
        remove_retired_workdirs(config.data_dir)

        # Resolved before serving, so a misconfigured provider or an unusable signing-keys directory fails boot rather
        # than the first request. Both are built only under `oauth`: under `none` there is no login mechanism to serve.
        process.resolver.get(IOAuthProviderRegistry)
        process.resolver.get(SigningKeyService | None)

        # Only once the store is at the expected schema head: a store mid-migration must
        # fail *readiness*, not *boot* (pinned:
        # `tests/component/test_readiness.py::test_ready_probe_false_on_unmigrated_store`).
        flow_driver: FlowDriver | None = None
        if readiness.evaluate().ready:
            open_tenants = process.tenants
            try:
                # The import is the hub's, recorded once into the one tenant it wrote, so any tenant answers it.
                LegacyStart(
                    recorded=any(imports.recorded() for _tenant, imports in open_tenants.every_open(ConfigImportStore)),
                    keys=(
                        legacy_keys_from_document(
                            config.config_path,
                            settings.footing.document,
                            settings.footing.environ,
                            strict=config.strict,
                        )
                        if settings is not None and settings.footing.document is not None
                        else read_legacy_keys(config.config_path, environ, strict=config.strict)
                    ),
                ).check()
            except LegacyStartRefused as refusal:
                raise ConfigError(str(refusal)) from refusal
            try:
                require_providers_configured(
                    {provider.name for provider in config.auth.oauth_providers},
                    process.resolver.get(IReadIdentityRepository).distinct_provider_names(),
                )
            except ProvidersOrphaned as refusal:
                raise ConfigError(str(refusal)) from refusal
            warn_forge_refusals(engine)
            try:
                require_keys_covered(
                    {
                        key_id
                        for _tenant, secrets in open_tenants.every_open(SecretStore)
                        for key_id in secrets.key_ids_in_use()
                    },
                    secret_keys.available_ids(),
                )
            except KeysUncovered as refusal:
                raise ConfigError(
                    f"stored secrets are sealed under key generation(s) {sorted(refusal.missing)} the hub key "
                    f"source does not hold — restore the generation under data/auth/secret-keys/ or set "
                    f"{ENV_SECRET_KEY}/{ENV_SECRET_KEY_PREVIOUS} to it"
                ) from refusal
            # Before the hub serves, in each open tenant: the actionless escalations first, so the flow driver's boot
            # reconcile finds those chunks escalated and submits none of them, then the turns the last process
            # left open.
            flow_driver = build_flow_driver(process)
            for tenant, reconciler in open_tenants.every_open(FlowLineReconciler):
                reconciler.escalate_actionless()
                try:
                    flow_driver.recover_turns(tenant)
                except Exception:
                    # Observe-only: a tenant whose lines cannot be recovered now is reconciled by the driver's ticks.
                    get_logger("winter_fleet.hub.flow_driver").exception(
                        "flow driver boot recovery failed", tenant_id=tenant
                    )
            Superuser(email=config.auth.superuser, auth=resolver.get(AuthService)).ensure()
            hub_events = resolver.get(HubEventLogService)
            _announce_started(expected, hub_events, clock)
            announce_rejected_tracing(tracing, hub_events, clock)
            announce_rejected_egress(config.egress, resolver.get(EgressBoot), hub_events, clock)
        # Present only under a controlled process clock; the test flow steps under the clock moves' one lock.
        control_lock = resolver.get(ClockControlLock | None)
        clock_controls = resolver.get(ClockControls | None)
        app = create_app(
            config,
            process=process,
            platform_tracing=platform_tracing,
            test_flow_router=(
                flow_control_router(flow_driver, clock, control_lock)
                if control_lock is not None and flow_driver is not None
                else None
            ),
            controlled_clock_router=clock_controls.router if clock_controls is not None else None,
        )
        # Lifespan and the CLI fallback share the hosted resources' one-shot cleanup.
        # Only a store at the expected head is reconciled; `lifespan` runs the driver it finds here.
        app.state.flow_driver = None if control_lock is not None else flow_driver
        app.state.hosted_cleanup = cleanup.pop_all()
        return app


def _announce_started(revision: str | None, hub_events: HubEventLogService, clock: IClock) -> None:
    """Every start that reaches a migrated store records one ``hub-started`` in the hub's own event log, naming the
    version and the store revision it serves."""
    hub_events.record(
        kind="hub-started",
        message=f"hub {__version__} started on store revision {revision}",
        detail={"version": __version__, "revision": revision},
        at=clock.now(),
    )


def announce_rejected_tracing(tracing: TracingSettings, hub_events: HubEventLogService, clock: IClock) -> None:
    """A rejected tracing setting never stops startup: the hub serves with tracing off and
    records one ``trace-config-rejected`` in the hub's own event log per start, naming the setting."""
    if tracing.state != "rejected":
        return
    hub_events.record(
        kind="trace-config-rejected",
        message=tracing.rejection_message("hub"),
        detail={"setting": tracing.setting, "value": tracing.value},
        at=clock.now(),
    )


def announce_rejected_egress(
    egress: EgressConfig, boot: EgressBoot, hub_events: HubEventLogService, clock: IClock
) -> None:
    """An export the hub cannot fully honor never stops startup, and records one ``egress-config-rejected`` in the
    hub's own event log per start. Without its format's extra the export is off and the event names the format;
    without the path hash key a hashing file path policy needs, only the events dataset is off and the event names the
    variable — never a key value."""
    variable = boot.missing_path_key()
    if boot.rejected is not None:
        message = f"fact egress is off: {boot.rejected}"
        detail = {"setting": "egress.format", "value": egress.format}
    elif variable is not None:
        message = f"fact egress: {missing_key_reason(variable)}"
        detail = {"setting": "egress.path_key_env", "value": variable}
    else:
        return
    hub_events.record(
        kind="egress-config-rejected",
        message=message,
        detail=detail,
        at=clock.now(),
    )


def _egress_path_key(egress: EgressConfig, environ: Mapping[str, str]) -> EgressPathKey:
    """The file path hash key, read once here from the variable ``egress.path_key_env`` names; empty is unset."""
    try:
        value = named_secret(egress.path_key_env, environ) or ""
    except SettingConflict as exc:
        raise ConfigError(str(exc)) from exc
    return EgressPathKey(value.encode() if value else None)


def create_app_for_export(flag_registry: FlagRegistry) -> FastAPI:
    """Build the app with throwaway config for OpenAPI export (no store, no dirs), its flags at ``flag_registry``'s
    defaults."""
    from pathlib import Path

    return create_app(HubConfig(root=Path("."), db_url="sqlite://", flag_registry=flag_registry))
