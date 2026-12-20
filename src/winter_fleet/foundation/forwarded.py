"""Trusted reverse-proxy forwarded-header resolution.

``X-Forwarded-Proto`` / ``X-Forwarded-For`` are honored **only** when the direct peer is a configured
trusted proxy, so an untrusted client cannot forge either; an empty registry (the default) resolves both
to their direct-connection values. Cross-cutting infrastructure with no domain rules
(``bzh:domain-core``), hence :mod:`winter_fleet.foundation`."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from ipaddress import IPv4Network, IPv6Network, ip_address, ip_network
from typing import cast

from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.untyped import as_list

_XFF_HEADER = "x-forwarded-for"
_XFP_HEADER = "x-forwarded-proto"


def _listed(value: object) -> Sequence[object] | None:
    if isinstance(value, tuple):
        return list(cast("tuple[object, ...]", value))
    return as_list(value)


@domain_model
@dataclass(frozen=True)
class TrustedProxies:
    """The configured reverse-proxy trust set. ``networks`` is empty by default, in which case every
    resolution returns its direct-connection input unchanged."""

    networks: tuple[IPv4Network | IPv6Network, ...] = ()

    @classmethod
    def parse(cls, entries: object) -> TrustedProxies:
        """Project raw ``trusted_proxies`` config entries (plain IPs or CIDRs) into
        parsed networks. A single host (``"10.0.0.4"``) becomes a ``/32`` (or ``/128``)
        network; a malformed entry raises :class:`ValueError`, so a bad config fails at
        load rather than silently trusting nothing."""
        listed = _listed(entries)
        if listed is None:
            return cls()
        return cls(tuple(ip_network(str(entry).strip(), strict=False) for entry in listed))

    @classmethod
    def entries(cls, raw: object, invalid: type[Exception]) -> tuple[str, ...]:
        """Authored ``trusted_proxies`` entries, validated through :meth:`parse` so a malformed
        one fails at config load and then carried verbatim — they round-trip to toml, and
        building the networks is the composition root's job. ``invalid`` is the caller's
        config-error type."""
        listed = _listed(raw)
        if listed is None:
            return ()
        entries = tuple(str(entry).strip() for entry in listed)
        try:
            cls.parse(entries)
        except ValueError as exc:
            raise invalid(f"trusted_proxies entry is not a valid IP or CIDR: {exc}") from exc
        return entries

    def _trusts(self, host: str | None) -> bool:
        """Whether ``host`` is one of the configured trusted proxies. A ``None`` peer or a non-IP
        token matches nothing."""
        if host is None or not self.networks:
            return False
        try:
            addr = ip_address(host)
        except ValueError:
            return False
        return any(addr in network for network in self.networks)

    def effective_scheme(self, *, direct_scheme: str, peer: str | None, forwarded_proto: str | None) -> str:
        """The effective request scheme: ``X-Forwarded-Proto``'s leftmost hop — the original client's
        scheme — when ``peer`` is a trusted proxy, otherwise ``direct_scheme``."""
        if not self._trusts(peer) or not forwarded_proto:
            return direct_scheme
        first_hop = forwarded_proto.split(",")[0].strip().lower()
        return first_hop or direct_scheme

    def effective_client_ip(self, *, direct_peer: str, forwarded_for: str | None) -> str:
        """The effective client IP: behind a trusted ``direct_peer``, the **rightmost untrusted hop**
        of ``X-Forwarded-For`` — the leftmost entry is forgeable, the first hop we do not control is
        not. Otherwise ``direct_peer`` stands (pinned by
        tests/unit/foundation/test_forwarded.py::test_client_ip_stops_at_the_first_untrusted_hop_from_the_right)."""
        if not self._trusts(direct_peer) or not forwarded_for:
            return direct_peer
        hops = [hop.strip() for hop in forwarded_for.split(",") if hop.strip()]
        for hop in reversed(hops):
            if not self._trusts(hop):
                return hop
        return direct_peer
