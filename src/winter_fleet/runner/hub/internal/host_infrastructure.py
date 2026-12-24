"""The host hub transport and registration factories."""

from collections.abc import Iterator
from dataclasses import dataclass

import httpx2

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.platform_tracing.handle import IPlatformTracing
from winter_fleet.runner.hub.client import IHostReporter, IHostReportSource
from winter_fleet.runner.hub.host_identity import HostIdentityHolder, IWriteHostIdentityRepository
from winter_fleet.runner.hub.host_options import HostHubOptions
from winter_fleet.runner.hub.host_registration import HostRegistration, HostRegistrationHolder, IRunnerRetirements
from winter_fleet.runner.hub.internal.http_hub import HttpHostHubClient
from winter_fleet.runner.hub.mark_reports import MarkReports


@dataclass(frozen=True)
class HostHubTransport:
    client: httpx2.Client


def open_host_hub_transport(options: HostHubOptions, tracing: IPlatformTracing) -> Iterator[HostHubTransport]:
    client = httpx2.Client(base_url=options.url, timeout=10.0)
    try:
        tracing.instrument_client(client)
    except BaseException as failure:
        try:
            client.close()
        except BaseException as cleanup:
            failure.add_note(f"closing the hub client after instrumentation also failed: {cleanup!r}")
        raise
    try:
        yield HostHubTransport(client)
    finally:
        client.close()


def host_hub_client(transport: HostHubTransport, options: HostHubOptions) -> HttpHostHubClient:
    return HttpHostHubClient(transport.client, token=options.token)


def host_registration_holder(options: HostHubOptions) -> HostRegistrationHolder:
    return HostRegistrationHolder.for_host(registered=bool(options.token))


def host_registration(
    client: IHostReporter,
    options: HostHubOptions,
    identities: IWriteHostIdentityRepository,
    identity: HostIdentityHolder,
    status: HostRegistrationHolder,
    clock: IClock,
    reports: IHostReportSource,
    retirements: IRunnerRetirements,
    marks: MarkReports,
) -> HostRegistration:
    return HostRegistration(
        client, reports.report, identities, identity, status, options.runners, retirements, clock, marks
    )
