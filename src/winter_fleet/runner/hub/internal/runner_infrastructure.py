"""A runner's hub token source over the host's sealed tokens, and its retirement watch, asking the hub over the
runner's own identity transport."""

from winter_fleet.runner.hub.identity import HubRunnerBinding, IReadRunnerIdentityRepository, IRecordRunnerRetired
from winter_fleet.runner.hub.identity_service import RetiredRunnerWatch
from winter_fleet.runner.hub.internal.http_hub import HttpHubClient, RunnerIdentityTransport
from winter_fleet.runner.hub.sealed_tokens import HubTokens, RunnerHubTokenSource


def runner_hub_token_source(tokens: HubTokens, binding: HubRunnerBinding) -> RunnerHubTokenSource:
    return RunnerHubTokenSource(tokens, binding.runner_id)


def retired_runner_watch(
    binding: HubRunnerBinding,
    rows: IReadRunnerIdentityRepository,
    retirement: IRecordRunnerRetired,
    transport: RunnerIdentityTransport,
) -> RetiredRunnerWatch:
    return RetiredRunnerWatch(
        runner_id=binding.runner_id,
        rows=rows,
        retirement=retirement,
        token_identity=HttpHubClient(transport.client),
    )
