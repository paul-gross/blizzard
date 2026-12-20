"""Exact-ID coding-harness bindings.

This registry resolves a recorded owner.  It never chooses a default, retries a
different binding, or otherwise substitutes one harness for another.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from winter_fleet.runner.harness.adapter import (
    IHarnessAdapter,
    IHarnessHealthProbe,
    IHarnessLifecycleAndVerdict,
    IHarnessModelResolution,
    IHarnessProviderOverload,
    IHarnessSelfTestSeam,
    IHarnessUsageAccounting,
    IHarnessUsageLimits,
    IHarnessWorkerLifecycle,
)
from winter_fleet.runner.harness.health_cache import IReadHarnessHealth
from winter_fleet.runner.harness.observation import IHarnessExecutionObservation
from winter_fleet.runner.harness.transcript import IHarnessTranscriptSource


class UnknownHarnessError(Exception):
    """The requested harness id has no binding in this runner."""

    def __init__(self, harness_id: str, known: tuple[str, ...]) -> None:
        super().__init__(f"unknown coding harness {harness_id!r}")
        self.harness_id = harness_id
        self.known = known


class UnavailableHarnessError(Exception):
    """A known harness cannot provide the requested capability on this runner."""

    def __init__(self, harness_id: str, capability: str) -> None:
        super().__init__(f"coding harness {harness_id!r} is unavailable for {capability}")
        self.harness_id = harness_id
        self.capability = capability


@dataclass(frozen=True)
class HarnessBinding:
    """The independently available seams supplied by one exact harness owner."""

    adapter: IHarnessAdapter | None = None
    transcript_source: IHarnessTranscriptSource | None = None
    execution_observation: IHarnessExecutionObservation | None = None


@dataclass(frozen=True)
class HarnessAssembly:
    """One harness's runtime pieces for one runner, assembled together so what they share is built once: its binding
    and its health probes, one per spawn root the assembly was given, in that order."""

    binding: HarnessBinding
    health_probes: tuple[IHarnessHealthProbe, ...]


class IHarnessLifecycleRegistry(Protocol):
    """The lifecycle-only slice of the registry — what a domain service resolves."""

    def lifecycle(self, harness_id: str) -> IHarnessWorkerLifecycle: ...


class IHarnessKnownRegistry(Protocol):
    """The id-enumeration slice of the registry."""

    @property
    def known_harnesses(self) -> tuple[str, ...]: ...


class ICurrentHarnessRegistry(Protocol):
    """Capture the registry and health cache of one published harness set."""

    def snapshot(self) -> tuple[IHarnessKnownRegistry, IReadHarnessHealth]: ...


class IHarnessLifecycleAndVerdictRegistry(Protocol):
    """The lifecycle-and-verdict slice of the registry."""

    def lifecycle_and_verdict(self, harness_id: str) -> IHarnessLifecycleAndVerdict: ...


class IHarnessModelResolutionRegistry(Protocol):
    """The model-resolution slice of the registry."""

    def model_resolution(self, harness_id: str) -> IHarnessModelResolution: ...


class IHarnessUsageAccountingRegistry(Protocol):
    """The usage-accounting slice of the registry."""

    def usage_accounting(self, harness_id: str) -> IHarnessUsageAccounting: ...


class IHarnessUsageLimitsRegistry(Protocol):
    """The usage-limits slice of the registry."""

    def usage_limits(self, harness_id: str) -> IHarnessUsageLimits: ...


class IHarnessProviderOverloadRegistry(Protocol):
    """The provider-overload slice of the registry."""

    def provider_overload(self, harness_id: str) -> IHarnessProviderOverload: ...


class IHarnessTranscriptSourceRegistry(Protocol):
    """The transcript-source slice of the registry."""

    def transcript_source(self, harness_id: str) -> IHarnessTranscriptSource: ...


class IHarnessExecutionObservationRegistry(Protocol):
    """The execution-observation slice of the registry."""

    def execution_observation(self, harness_id: str) -> IHarnessExecutionObservation: ...


class IHarnessSelfTestRegistry(Protocol):
    """The self-test slice of the registry."""

    def self_test(self, harness_id: str) -> IHarnessSelfTestSeam: ...


class IHarnessRegistry(
    IHarnessKnownRegistry,
    IHarnessLifecycleRegistry,
    IHarnessLifecycleAndVerdictRegistry,
    IHarnessModelResolutionRegistry,
    IHarnessUsageAccountingRegistry,
    IHarnessUsageLimitsRegistry,
    IHarnessProviderOverloadRegistry,
    IHarnessTranscriptSourceRegistry,
    IHarnessExecutionObservationRegistry,
    IHarnessSelfTestRegistry,
    Protocol,
):
    """Resolve one harness's seams by its exact stable id: the composition of every role slice
    (``bzh:seam-size-ceiling``), for roots and edges that thread the whole registry on."""


class HarnessRegistry:
    """A harness set's immutable-in-practice registry of explicitly configured bindings.

    See ``bzh:pluggable-seams`` for binding lifetime."""

    def __init__(self, bindings: Mapping[str, HarnessBinding] | None = None) -> None:
        self._bindings = dict(bindings or {})

    @property
    def known_harnesses(self) -> tuple[str, ...]:
        return tuple(self._bindings)

    def lifecycle(self, harness_id: str) -> IHarnessWorkerLifecycle:
        return self._adapter(harness_id)

    def lifecycle_and_verdict(self, harness_id: str) -> IHarnessLifecycleAndVerdict:
        return self._adapter(harness_id)

    def self_test(self, harness_id: str) -> IHarnessSelfTestSeam:
        return self._adapter(harness_id)

    def model_resolution(self, harness_id: str) -> IHarnessModelResolution:
        return self._adapter(harness_id)

    def usage_accounting(self, harness_id: str) -> IHarnessUsageAccounting:
        return self._adapter(harness_id)

    def usage_limits(self, harness_id: str) -> IHarnessUsageLimits:
        return self._adapter(harness_id)

    def provider_overload(self, harness_id: str) -> IHarnessProviderOverload:
        return self._adapter(harness_id)

    def transcript_source(self, harness_id: str) -> IHarnessTranscriptSource:
        binding = self._binding(harness_id)
        if binding.transcript_source is None:
            raise UnavailableHarnessError(harness_id, "transcript source")
        return binding.transcript_source

    def execution_observation(self, harness_id: str) -> IHarnessExecutionObservation:
        binding = self._binding(harness_id)
        if binding.execution_observation is None:
            raise UnavailableHarnessError(harness_id, "execution observation")
        return binding.execution_observation

    def _adapter(self, harness_id: str) -> IHarnessAdapter:
        binding = self._binding(harness_id)
        if binding.adapter is None:
            raise UnavailableHarnessError(harness_id, "adapter")
        return binding.adapter

    def _binding(self, harness_id: str) -> HarnessBinding:
        binding = self._bindings.get(harness_id)
        if binding is None:
            raise UnknownHarnessError(harness_id, self.known_harnesses)
        return binding
