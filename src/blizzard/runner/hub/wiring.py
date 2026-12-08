"""The hub area's aliases onto the host store adapters it is handed, and the keys the served app reads over them."""

from __future__ import annotations

from blizzard.foundation.registry.interface import Lifetime, Ref, Registry, ServiceAbsent, port, unsupplied
from blizzard.runner.hub.client import IHostFactPusher, IHostHubClient, IHostReporter, ITokenIdentityReader
from blizzard.runner.hub.flags import borrowed_runner_flags
from blizzard.runner.hub.held_token import HubTokenHolder, ICurrentHubToken
from blizzard.runner.hub.host_identity import (
    HostIdentityHolder,
    ICurrentHostIdentity,
    IReadHostIdentityRepository,
    IWriteHostIdentityRepository,
    seeded_host_identity,
)
from blizzard.runner.hub.host_registration import HostRegistration, HostRegistrationHolder, ICurrentHostRegistration
from blizzard.runner.hub.hub_version import HubVersionHolder
from blizzard.runner.hub.identity import (
    ICurrentIdentityVerdict,
    ICurrentRunnerIdentity,
    IdentityVerdictHolder,
    IIdentityOnContact,
    IReadRunnerIdentityRepository,
    IRecordRunnerRetired,
    IRunnerIdentityStore,
    seeded_runner_identity,
)
from blizzard.runner.hub.internal.host_infrastructure import (
    HostHubTransport,
    host_hub_client,
    host_registration,
    host_registration_holder,
    open_host_hub_transport,
)
from blizzard.runner.hub.internal.runner_infrastructure import retired_runner_watch, runner_hub_token_source
from blizzard.runner.hub.internal.token_file import DotenvTokenFiles
from blizzard.runner.hub.outbound_buffer import IReadOutboundRepository, IWriteOutboundRepository
from blizzard.runner.hub.sealed_tokens import HubTokens, IReadHubTokenRepository, IWriteHubTokenRepository
from blizzard.runner.hub.served_projects import IReadServedProjectsRepository, IWriteServedProjectsRepository
from blizzard.runner.store_label import RUNNER_STORE

#: What answers a resolution of the host's hub transport, client ports or registration step without a host token.
HOST_HUB_TRANSPORT_ABSENT = "host hub transport"
HOST_HUB_CLIENT_ABSENT = "host hub client"
HOST_REGISTRATION_ABSENT = "host registration"


def register_host_store_ports(
    registry: Registry,
    host_identity: Ref[IWriteHostIdentityRepository],
    hub_tokens: Ref[IWriteHubTokenRepository],
) -> None:
    """Alias this area's host ports onto the adapters handed by the process root."""
    registry.alias(port(IReadHostIdentityRepository), host_identity)
    registry.alias(port(IWriteHostIdentityRepository), host_identity)
    registry.alias(port(IReadHubTokenRepository), hub_tokens)
    registry.alias(port(IWriteHubTokenRepository), hub_tokens)


def register_token_files(registry: Registry) -> Ref[DotenvTokenFiles]:
    """Runner tokens in host directories' ``.env`` files, for a command that moves a runner between hosts."""
    return registry.service(DotenvTokenFiles, lifetime=Lifetime.COMMAND)


def register_host_tokens(registry: Registry) -> None:
    """The host's one sealed hub tokens."""
    registry.service(HubTokens, lifetime=Lifetime.PROCESS)


def register_host_infrastructure(registry: Registry, *, registered: bool) -> Ref[IHostHubClient] | None:
    """The host identity and registration holders and the sealed hub tokens, on every host. The hub transport, client
    ports and registration step are absent unless ``registered``. Answers the hub client's ``Ref``, else ``None``."""
    register_host_tokens(registry)
    identity = registry.factory(seeded_host_identity, lifetime=Lifetime.PROCESS)
    registry.alias(port(ICurrentHostIdentity), identity)
    holder = registry.factory(host_registration_holder, lifetime=Lifetime.PROCESS)
    registry.alias(port(ICurrentHostRegistration), holder)
    client = None
    registration = None
    transport = None
    if registered:
        transport = registry.resource(open_host_hub_transport, lifetime=Lifetime.PROCESS)
        client = registry.factory(host_hub_client, lifetime=Lifetime.PROCESS)
        registry.alias(port(IHostHubClient), client)
        registry.alias(port(IHostReporter), client)
        registry.alias(port(IHostFactPusher), client)
        registration = registry.factory(host_registration, lifetime=Lifetime.PROCESS)
    else:
        registry.absent(port(HostHubTransport), lifetime=Lifetime.PROCESS, label=HOST_HUB_TRANSPORT_ABSENT)
        for client_port in (IHostHubClient, IHostReporter, IHostFactPusher):
            registry.absent(port(client_port), lifetime=Lifetime.PROCESS, label=HOST_HUB_CLIENT_ABSENT)
        registry.absent(port(HostRegistration), lifetime=Lifetime.PROCESS, label=HOST_REGISTRATION_ABSENT)
    registry.optional(port(HostHubTransport), transport, lifetime=Lifetime.PROCESS)
    registry.optional(port(IHostHubClient), client, lifetime=Lifetime.PROCESS)
    registry.optional(port(HostRegistration), registration, lifetime=Lifetime.PROCESS)
    return client


def register_runner_store_ports(
    registry: Registry,
    identity: Ref[IRunnerIdentityStore],
    outbound: Ref[IWriteOutboundRepository],
    served_projects: Ref[IWriteServedProjectsRepository],
) -> None:
    """Alias this area's runner ports onto the runner's adapters handed by the process root."""
    registry.alias(port(IReadRunnerIdentityRepository), identity)
    registry.alias(port(IRunnerIdentityStore), identity)
    registry.alias(port(IReadOutboundRepository), outbound)
    registry.alias(port(IWriteOutboundRepository), outbound)
    registry.alias(port(IReadServedProjectsRepository), served_projects)
    registry.alias(port(IWriteServedProjectsRepository), served_projects)


def register_runner_infrastructure(registry: Registry, retirement: Ref[IRecordRunnerRetired]) -> None:
    """Each runner's hub version and identity holders, the identity seeded from its store at schema head, the source
    of its hub token, and the watch recording its retirement through ``retirement``."""
    registry.service(HubVersionHolder, lifetime=Lifetime.RUNNER)
    registry.factory(runner_hub_token_source, lifetime=Lifetime.RUNNER)
    identity = registry.factory(seeded_runner_identity, lifetime=Lifetime.RUNNER)
    registry.alias(port(ICurrentRunnerIdentity), identity)
    registry.alias(port(IRecordRunnerRetired), retirement)
    registry.factory(retired_runner_watch, lifetime=Lifetime.RUNNER)


def host_maybe_hub_tokens(tokens: HubTokens) -> HubTokens | None:
    return tokens


def runner_current_hub_token(token: HubTokenHolder) -> ICurrentHubToken:
    return token


def served_identity_verdict(verdict: IdentityVerdictHolder) -> ICurrentIdentityVerdict | None:
    return verdict


def unregistered_host_identity() -> ICurrentHostIdentity:
    """The host identity of an app built without a host root: one holding none."""
    return HostIdentityHolder()


def unregistered_host_registration() -> ICurrentHostRegistration:
    """The host registration of an app built without a host root: one standing unregistered."""
    return HostRegistrationHolder.for_host(registered=False)


def app_runner_identity(identity: ICurrentRunnerIdentity | None) -> ICurrentRunnerIdentity:
    """The served runner's own identity, the app's; absent without one."""
    if identity is None:
        raise ServiceAbsent(RUNNER_IDENTITY_ABSENT)
    return identity


#: What answers a resolution of a host-free runner child's identity on an app that holds none.
RUNNER_IDENTITY_ABSENT = "runner identity"


def register_served(registry: Registry) -> None:
    """The hub area's keys the served app reads over the host's: its tokens, and each runner child's held token and
    identity verdict."""
    registry.factory(host_maybe_hub_tokens, lifetime=Lifetime.PROCESS)
    token = registry.factory(runner_current_hub_token, lifetime=Lifetime.RUNNER)
    registry.optional(port(ICurrentHubToken), token, lifetime=Lifetime.RUNNER)
    registry.factory(served_identity_verdict, lifetime=Lifetime.RUNNER)


def register_host_free(registry: Registry) -> None:
    """The hub area's keys on the graph an app built without a host root serves from: the host's identity and
    registration standing unregistered, and no runner identity or sealed tokens; and each runner child's flags, the
    app's own, with no identity verdict, held token, identity check or token reader."""
    registry.factory(unregistered_host_identity, lifetime=Lifetime.PROCESS)
    registry.factory(unregistered_host_registration, lifetime=Lifetime.PROCESS)
    registry.factory(unsupplied(ICurrentRunnerIdentity | None), lifetime=Lifetime.PROCESS)
    registry.factory(unsupplied(HubTokens | None), lifetime=Lifetime.PROCESS)
    registry.factory(borrowed_runner_flags, lifetime=Lifetime.RUNNER)
    registry.factory(app_runner_identity, lifetime=Lifetime.RUNNER)
    registry.factory(unsupplied(ICurrentIdentityVerdict | None), lifetime=Lifetime.RUNNER)
    registry.factory(unsupplied(ICurrentHubToken | None), lifetime=Lifetime.RUNNER)
    registry.factory(unsupplied(IIdentityOnContact | None), lifetime=Lifetime.RUNNER)
    registry.factory(unsupplied(ITokenIdentityReader | None), lifetime=Lifetime.RUNNER)


def register_store_free(registry: Registry) -> None:
    """Declare the outbound buffer's reads absent on a graph with no store."""
    registry.absent(port(IReadOutboundRepository), lifetime=Lifetime.RUNNER, label=RUNNER_STORE)
