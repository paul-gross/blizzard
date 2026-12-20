"""The one platform-tracing handle of a process.

Off unless both switches are on: ``[tracing] platform`` and an OTLP endpoint the fleet-trace settings
accept. The SDK pipeline and every instrumentation package are imported only on the enabled path."""

from __future__ import annotations

from collections.abc import Callable, Mapping, MutableMapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from typing import TYPE_CHECKING, Any, Protocol

from fastapi.telemetry import TelemetryConfig

from winter_fleet.foundation.platform_tracing.received import ReceivedSpan
from winter_fleet.foundation.platform_tracing.tracer import IPlatformTracer, NoopPlatformTracer
from winter_fleet.foundation.trace_export.config import TracingConfig
from winter_fleet.foundation.trace_export.settings import TracingSettings

if TYPE_CHECKING:
    import httpx2
    from opentelemetry.sdk.trace.export import SpanExporter
    from sqlalchemy import Engine

ScopeFilter = Callable[[MutableMapping[str, Any]], bool]
#: The attributes a span carries, asked as it starts; a span started while this answers ``None`` is never exported.
SpanStamp = Callable[[], Mapping[str, str] | None]


def platform_tracing_enabled(config: TracingConfig, environ: Mapping[str, str]) -> bool:
    return config.platform and TracingSettings.of(environ).enabled()


class IPlatformTracing(Protocol):
    @property
    def enabled(self) -> bool:
        """Whether platform spans are being recorded by this process."""
        ...

    @property
    def tracer(self) -> IPlatformTracer: ...

    def stamping(self, stamp: SpanStamp) -> AbstractContextManager[None]:
        """Every span opened inside — and every span opened under one of them, wherever it opens — carries what
        ``stamp`` answers as it starts, in place of the process's own stamp; opens no span itself."""
        ...

    def stamped(self, stamp: SpanStamp) -> IPlatformTracer:
        """:attr:`tracer`, with each span it opens, and its descendants, stamped as :meth:`stamping` stamps."""
        ...

    def fastapi_telemetry(self, *, exclude: ScopeFilter | None = None) -> TelemetryConfig:
        """The ``FastAPI(telemetry=...)`` config for one app; ``exclude`` skips a request's server span."""
        ...

    def instrument_engine(self, engine: Engine) -> None: ...

    def instrument_client(self, client: httpx2.Client | httpx2.AsyncClient) -> None: ...

    def suppressed(self) -> AbstractContextManager[object]:
        """No span of any instrumentation starts inside — an excluded request's children included."""
        ...

    def forward(self, spans: Sequence[ReceivedSpan], resource_service_name: str) -> None:
        """Hand already-admitted spans to the process's own export pipeline, under this process's resource
        with ``service.name`` replaced by ``resource_service_name``. A no-op when platform tracing is off."""
        ...

    def shutdown(self, timeout: float) -> None:
        """Flush what is buffered, waiting at most ``timeout`` seconds, then stop."""
        ...


class IInstrumentClient(Protocol):
    """The hook that instruments one HTTP client, sync or async; its own key so a consumer asks for the role."""

    def __call__(self, client: httpx2.Client | httpx2.AsyncClient) -> None: ...


#: The framework telemetry of an app with no platform tracing: no spans, no auto-configured exporters.
DISABLED_TELEMETRY: TelemetryConfig = {"tracing": False, "auto_configure": False}


class DisabledPlatformTracing:
    def __init__(self) -> None:
        self._tracer = NoopPlatformTracer()

    @property
    def enabled(self) -> bool:
        return False

    @property
    def tracer(self) -> IPlatformTracer:
        return self._tracer

    def stamping(self, stamp: SpanStamp) -> AbstractContextManager[None]:
        return nullcontext()

    def stamped(self, stamp: SpanStamp) -> IPlatformTracer:
        return self._tracer

    def fastapi_telemetry(self, *, exclude: ScopeFilter | None = None) -> TelemetryConfig:
        return DISABLED_TELEMETRY

    def instrument_engine(self, engine: Engine) -> None:
        return None

    def instrument_client(self, client: httpx2.Client | httpx2.AsyncClient) -> None:
        return None

    def suppressed(self) -> AbstractContextManager[object]:
        return nullcontext()

    def forward(self, spans: Sequence[ReceivedSpan], resource_service_name: str) -> None:
        return None

    def shutdown(self, timeout: float) -> None:
        return None


def build_platform_tracing(
    config: TracingConfig,
    environ: Mapping[str, str],
    *,
    resource: Mapping[str, str],
    scope: str,
    scope_version: str,
    stamp: SpanStamp | None = None,
    exporter: SpanExporter | None = None,
) -> IPlatformTracing:
    """The process's handle. ``stamp`` is the process's own :data:`SpanStamp`; ``exporter`` replaces the OTLP
    exporter."""
    if not platform_tracing_enabled(config, environ):
        return DisabledPlatformTracing()
    from winter_fleet.foundation.platform_tracing.internal.pipeline import EnabledPlatformTracing

    return EnabledPlatformTracing.build(
        config.platform_sample_ratio,
        environ,
        resource=resource,
        scope=scope,
        scope_version=scope_version,
        stamp=stamp,
        exporter=exporter,
    )
