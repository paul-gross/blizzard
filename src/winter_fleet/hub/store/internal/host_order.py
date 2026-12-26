"""Shared display order for hosts and the runners grouped under them."""

from winter_fleet.hub.store import schema as s

HOST_ORDER = (s.hosts.c.display_position.nulls_first(), s.hosts.c.added_at, s.hosts.c.host_id)
