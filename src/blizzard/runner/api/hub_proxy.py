"""The runner's layered forward to the hub (``canon:one-owner``).

Every runner-local route that answers from hub state forwards through here, under the
runner's own fleet credential — a worker never holds one and never reaches the hub
directly."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx2
import structlog
from fastapi import Request, Response, status
from fastapi.exceptions import HTTPException

from blizzard.foundation.clock import IMonotonicClock
from blizzard.foundation.logging import get_logger
from blizzard.foundation.runner_identity_state import IdentityState
from blizzard.foundation.untyped import as_table
from blizzard.runner.api.wiring import RunnerWiring, not_wired
from blizzard.runner.config import RunnerConfig
from blizzard.runner.hub.client import HubClientError, ITokenIdentityReader
from blizzard.runner.hub.held_token import ICurrentHubToken
from blizzard.runner.hub.identity import IdentityVerdict, IIdentityOnContact
from blizzard.wire.problem_reading import read_problem

# The per-attempt bound: the timeout on any single outbound request this proxy makes.
HUB_TIMEOUT = 15.0
# The whole-forward bound a caller-less ``GET`` retries within; pinned at
# tests/unit/runner/test_pin_misc.py::test_the_hub_retry_ceiling_leaves_the_worker_read_timeout_room.
HUB_RETRY_CEILING = 25.0
# A gateway restart answers one of these while it is mid-swap; a `GET` retries past them.
_RETRYABLE_STATUSES = frozenset(
    {status.HTTP_502_BAD_GATEWAY, status.HTTP_503_SERVICE_UNAVAILABLE, status.HTTP_504_GATEWAY_TIMEOUT}
)
# Bounded backoff between retries — the last value repeats for any retry past it.
RETRY_BACKOFF_SECONDS: tuple[float, ...] = (0.5, 1.0, 2.0, 4.0, 8.0)


def _backoff(retries_so_far: int) -> float:
    return RETRY_BACKOFF_SECONDS[min(retries_so_far, len(RETRY_BACKOFF_SECONDS) - 1)]


def _unverified(verdict: IdentityVerdict) -> str:
    if verdict.state is IdentityState.UNCHECKED:
        return "runner_identity_unverified: this runner has not yet verified its token with the hub"
    code = {
        IdentityState.MISMATCHED: "runner_identity_mismatch",
        IdentityState.REFUSED: "runner_token_refused",
        IdentityState.NOT_HELD: "runner_halted_by_host",
        IdentityState.TENANT_DIFFERS: "runner_halted_by_host",
        IdentityState.VERSION_REFUSED: "runner_version_refused",
    }[verdict.state]
    remedy = verdict.remedy()
    return f"{code}: {verdict.refusal()}" + (f"; {remedy}" if remedy is not None else "")


#: The upstream headers a relayed refusal keeps: how to authenticate again, and when to retry.
_RELAYED_HEADERS = ("www-authenticate", "retry-after")


#: The refusal statuses a hub-proxied route relays, each declared as the base problem a client reads.
RELAYED_REFUSALS: dict[int | str, dict[str, Any]] = {
    code: {
        "description": "A refusal the hub answered, relayed as the hub sent it.",
        "content": {"application/problem+json": {"schema": {"$ref": "#/components/schemas/Problem"}}},
    }
    for code in (
        status.HTTP_400_BAD_REQUEST,
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_409_CONFLICT,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        status.HTTP_503_SERVICE_UNAVAILABLE,
    )
}

# A proxied 422 can also be FastAPI's own request validation response.
RELAYED_REFUSALS[status.HTTP_422_UNPROCESSABLE_CONTENT]["content"]["application/json"] = {
    "schema": {"$ref": "#/components/schemas/HTTPValidationError"}
}


class UpstreamRefusal(HTTPException):
    """A refusal the hub answered with a JSON object body, relayed to the runner's caller as the hub sent it: the body,
    the status, the ``Content-Type`` and the authentication and throttling headers. ``detail`` carries the flattened
    text for a caller that only reads the status."""

    def __init__(self, upstream: httpx2.Response, detail: str) -> None:
        headers = {name: upstream.headers[name] for name in _RELAYED_HEADERS if name in upstream.headers}
        super().__init__(status_code=upstream.status_code, detail=detail, headers=headers or None)
        self.body = upstream.content
        # SIM401 would rewrite this to ``.get``, whose receiver the producer-delegation guards cannot resolve.
        self.media_type = upstream.headers["content-type"] if "content-type" in upstream.headers else "application/json"  # noqa: SIM401
        #: The relayed problem's ``type``; ``None`` for a body that predates problem details.
        self.problem_type: str | None = read_problem(upstream.json()).type


async def relay_upstream_refusal(request: Request, exc: Exception) -> Response:
    """Answer a relayed hub refusal byte for byte."""
    assert isinstance(exc, UpstreamRefusal)
    return Response(content=exc.body, status_code=exc.status_code, headers=exc.headers, media_type=exc.media_type)


def _refusal(upstream: httpx2.Response) -> HTTPException:
    """The runner's answer to a hub refusal: the hub's own JSON object body when it sent one, else its text as a
    ``detail``."""
    detail = HubProxy.detail_of(upstream)
    try:
        body: object = upstream.json()
    except ValueError:
        return HTTPException(status_code=upstream.status_code, detail=detail)
    if isinstance(body, dict):
        return UpstreamRefusal(upstream, detail)
    return HTTPException(status_code=upstream.status_code, detail=detail)


def wiring_to_hub(config: RunnerConfig | None) -> RunnerConfig:
    """``config`` when it names a hub, else the ``503`` a runner wired to none answers."""
    if config is None or not config.hub_url:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="runner not wired to a hub — start via `blizzard runner host`",
        )
    return config


@dataclass(frozen=True)
class HubProxies:
    """One runner's forward channels to the hub, each built by :meth:`named` where the forward happens; a runner with
    no hub or no proxy client refuses there, the unwired hub first."""

    config: RunnerConfig | None
    proxy_client: httpx2.Client | None
    clock: IMonotonicClock
    token: ICurrentHubToken | None
    identity: IIdentityOnContact | None
    token_identity: ITokenIdentityReader | None

    def named(self, what: str) -> HubProxy:
        """The channel a route forwards through, named by ``what`` for its failure log."""
        config = wiring_to_hub(self.config)
        if self.proxy_client is None:
            raise not_wired("hub proxy client")
        return HubProxy(config, what, self.proxy_client, self.clock, self.token, self.identity, self.token_identity)


@dataclass(frozen=True)
class HubProxy:
    """One route's forward channel to the hub, named by ``what`` for its failure log."""

    config: RunnerConfig
    what: str
    client: httpx2.Client
    clock: IMonotonicClock
    #: The token the forward presents — the runner's held one; ``config``'s own when none is wired.
    token: ICurrentHubToken | None = None
    #: The identity check the forward waits on — it forwards only once the token is verified to name the
    #: store's runner; ungated when none is wired.
    identity: IIdentityOnContact | None = None
    #: Where the identity check asks the hub which runner the token belongs to.
    token_identity: ITokenIdentityReader | None = None

    @classmethod
    def of(cls, request: Request, what: str) -> HubProxy:
        """This runner's channel to the hub, or ``503`` when it is wired to none — built where
        the forward happens, so a lease-scoped route authorizes before reaching here."""
        wiring = RunnerWiring.of(request)
        config = wiring_to_hub(wiring.maybe_config())
        return HubProxies(
            config,
            wiring.hub_proxy_client(),
            wiring.hub_retry_clock(),
            wiring.maybe_hub_token(),
            wiring.maybe_identity_check(),
            wiring.maybe_token_identity(),
        ).named(what)

    def get(
        self,
        path: str,
        *,
        expect: int = status.HTTP_200_OK,
        timeout: float | None = None,
        severity: str = "error",
        params: dict[str, str] | None = None,
        **fields: object,
    ) -> httpx2.Response:
        return self.forward("GET", path, expect=expect, timeout=timeout, severity=severity, params=params, **fields)

    def post(
        self,
        path: str,
        *,
        expect: int = status.HTTP_202_ACCEPTED,
        timeout: float | None = None,
        severity: str = "error",
        params: dict[str, str] | None = None,
        json_body: object | None = None,
        **fields: object,
    ) -> httpx2.Response:
        return self.forward(
            "POST",
            path,
            expect=expect,
            timeout=timeout,
            severity=severity,
            params=params,
            json_body=json_body,
            **fields,
        )

    def forward(
        self,
        method: str,
        path: str,
        *,
        expect: int,
        timeout: float | None = None,
        severity: str = "error",
        params: dict[str, str] | None = None,
        json_body: object | None = None,
        **fields: object,
    ) -> httpx2.Response:
        """Forward ``method path``, or raise ``502`` unreachable / the upstream status verbatim.

        While the loop has not checked the runner's identity, the forward first asks the hub which runner
        its token belongs to, retrying a hub that does not answer within the same budget as a ``GET`` and
        failing it as an outage, ``503``, once that is spent. A token not verified
        to name the configured runner answers ``503`` with the reason, forwarding nothing.

        A ``GET`` retries a transport error or a ``502``/``503``/``504`` with bounded backoff,
        within ``timeout`` when the caller supplies one or ``HUB_RETRY_CEILING`` otherwise —
        that whole-forward budget, not ``HUB_TIMEOUT``, is what ``timeout`` means for a
        retrying call, and each attempt's own timeout is whichever of ``HUB_TIMEOUT`` and the
        budget remaining is smaller. Every other status mismatching ``expect`` raises verbatim
        on the first response. A ``POST`` never retries; it runs at exactly the resolved
        budget (the caller's ``timeout`` or ``HUB_TIMEOUT``). ``severity`` names the
        structlog level the exhausted-forward line logs at — every route keeps ``error``
        unless it opts into a lower one for a tolerated failure. ``json_body`` is sent as the JSON request
        body. ``fields`` add a structured subject to that line."""
        self._verify_identity(timeout)
        return self._forward(
            method,
            path,
            expect=expect,
            timeout=timeout,
            severity=severity,
            params=params,
            json_body=json_body,
            **fields,
        )

    def _forward(
        self,
        method: str,
        path: str,
        *,
        expect: int,
        timeout: float | None,
        severity: str,
        params: dict[str, str] | None,
        json_body: object | None = None,
        **fields: object,
    ) -> httpx2.Response:
        url = f"{self.config.hub_url.rstrip('/')}{path}"
        retryable = method == "GET"
        budget = timeout if timeout is not None else (HUB_RETRY_CEILING if retryable else HUB_TIMEOUT)
        started = self.clock.monotonic()
        retries = 0
        while True:
            # The first attempt gets exactly `budget` (clamped to the per-attempt bound) —
            # a caller-supplied `timeout` must land on the wire unchanged, not shaved by the
            # cost of reading the clock. Only a retry's attempt is drawn from what is left.
            remaining = budget if retries == 0 else budget - (self.clock.monotonic() - started)
            attempt_timeout = max(min(HUB_TIMEOUT, remaining), 0.001) if retryable else budget
            try:
                upstream = self.client.request(
                    method,
                    url,
                    headers=(self.token or self.config).auth_headers(),
                    timeout=attempt_timeout,
                    params=params,
                    json=json_body,
                )
            except httpx2.HTTPError as exc:
                if retryable and self._may_retry(retries, budget, started):
                    self.clock.sleep(_backoff(retries))
                    retries += 1
                    continue
                log = getattr(self._log(), severity)
                log(f"{self.what} proxy could not reach the hub", url=url, error=str(exc), **fields)
                raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"hub unreachable: {exc}") from exc

            if upstream.status_code == expect:
                if retries:
                    self._log().warning(f"{self.what} proxy recovered from the hub", url=url, retries=retries, **fields)
                return upstream

            if not (retryable and upstream.status_code in _RETRYABLE_STATUSES):
                raise _refusal(upstream)

            if self._may_retry(retries, budget, started):
                self.clock.sleep(_backoff(retries))
                retries += 1
                continue
            raise _refusal(upstream)

    def _verify_identity(self, timeout: float | None) -> None:
        """Return once the token is verified to name the configured runner; raise ``503`` with the reason
        when it is not, or when the hub stays silent through the identity read's retry budget."""
        if self.identity is None:
            return
        if self.token_identity is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="runner wired an identity check without a way to read the token's identity",
            )
        budget = timeout if timeout is not None else HUB_RETRY_CEILING
        started = self.clock.monotonic()
        retries = 0
        while True:
            try:
                verdict = self.identity.verdict_on_contact(self.token_identity)
                break
            except HubClientError as exc:
                if self._may_retry(retries, budget, started):
                    self.clock.sleep(_backoff(retries))
                    retries += 1
                    continue
                self._log().error(f"{self.what} proxy could not verify its token with the hub", error=str(exc))
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="the hub is unreachable"
                ) from exc
        if verdict.state is not IdentityState.MATCHED:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_unverified(verdict))

    def _may_retry(self, retries: int, budget: float, started: float) -> bool:
        """Whether one more attempt is worth scheduling: the *whole* next backoff — not
        merely some slack — still lands inside the budget, since the delay itself is never
        charged against the elapsed time it gates."""
        return budget - (self.clock.monotonic() - started) > _backoff(retries)

    def _log(self) -> structlog.stdlib.BoundLogger:
        # The route module's own logger — `what` is its module name in hyphens.
        return get_logger(f"blizzard.runner.api.{self.what.replace('-', '_')}")

    @staticmethod
    def detail_of(response: httpx2.Response) -> str:
        """The hub's error detail, unwrapped from its JSON body when present."""
        try:
            payload = as_table(response.json())
        except ValueError:
            return response.text
        if payload is not None and "detail" in payload:
            return str(payload["detail"])
        return response.text
