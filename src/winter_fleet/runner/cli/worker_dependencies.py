"""Session-bound worker command collaborators and their factories."""

from dataclasses import dataclass

from winter_fleet.cli.collaborators import ClientFactory
from winter_fleet.cli.operator_trace import ITraceHeaders
from winter_fleet.runner.cli.worker_call import WorkerCall, WorkerPolicy, WorkerSession


@dataclass(frozen=True)
class WorkerHook:
    call: WorkerCall | None


HEARTBEAT_POLICY = WorkerPolicy("heartbeat", soft=True, traced=False)


class Heartbeat:
    """Reports this worker alive under :data:`HEARTBEAT_POLICY`, whatever the policy of the command sending it."""

    def __init__(self, session: WorkerSession, client_factory: ClientFactory, trace_headers: ITraceHeaders) -> None:
        self._session = session
        self._client_factory = client_factory
        self._trace_headers = trace_headers

    def send(self) -> None:
        """One report, failing soft: a missing identity or an unreachable runner is said on stderr only."""
        worker = WorkerCall.select(
            self._session,
            HEARTBEAT_POLICY,
            client_factory=self._client_factory,
            trace_headers=self._trace_headers,
        )
        if worker is not None:
            worker.soft_post(
                "/api/heartbeat", failure="could not reach the runner", json_body={"lease_id": worker.lease_id}
            )


@dataclass(frozen=True)
class WorkerOperation:
    session: WorkerSession
    policy: WorkerPolicy
    client_factory: ClientFactory
    trace_headers: ITraceHeaders

    def call(self) -> WorkerCall:
        worker = WorkerCall.select(
            self.session, self.policy, client_factory=self.client_factory, trace_headers=self.trace_headers
        )
        assert worker is not None
        return worker


def worker(
    session: WorkerSession, policy: WorkerPolicy, client_factory: ClientFactory, trace_headers: ITraceHeaders
) -> WorkerCall:
    worker = WorkerCall.select(session, policy, client_factory=client_factory, trace_headers=trace_headers)
    assert worker is not None
    return worker


def hook(
    session: WorkerSession, policy: WorkerPolicy, client_factory: ClientFactory, trace_headers: ITraceHeaders
) -> WorkerHook:
    return WorkerHook(WorkerCall.select(session, policy, client_factory=client_factory, trace_headers=trace_headers))


def operation(
    session: WorkerSession, policy: WorkerPolicy, client_factory: ClientFactory, trace_headers: ITraceHeaders
) -> WorkerOperation:
    return WorkerOperation(session, policy, client_factory, trace_headers)
