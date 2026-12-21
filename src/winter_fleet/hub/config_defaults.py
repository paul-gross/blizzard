"""The defaults of the hub's config keys, named once for the loader and for the registry that documents them."""

from __future__ import annotations

from winter_fleet.foundation.setting_names import HUB_DB_URL, HUB_HOST, HUB_PORT
from winter_fleet.hub.domain.sweeps.names import SweepName

DEFAULT_SWEEP_INTERVALS = {
    SweepName.EVENT_DERIVATION: 60,
    SweepName.CLOSE_DRAIN: 60,
    SweepName.TENANT_TEARDOWN: 30,
    SweepName.CADENCE: 60,
}

#: The variables that supply ``host``, ``port`` and ``db_url`` over the file; the registry declares each as its key's
#: ``env``. The store URL varies by environment rather than being baked per image, and every verb honors it alike.
ENV_HOST = HUB_HOST.name
ENV_PORT = HUB_PORT.name
ENV_DB_URL = HUB_DB_URL.name

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8421

#: The human-auth rollout knob: `none` resolves every request to an implicit identity; `oauth` activates sessions.
AUTH_MODE_NONE = "none"
AUTH_MODE_OAUTH = "oauth"

#: Forge-status sweep cadence, in seconds.
DEFAULT_ANNOTATION_INTERVAL_SECONDS = 120
#: A hub action pass's bound, in seconds.
DEFAULT_ACTION_PASS_SECONDS = 300
#: Idle interval between delivery driver ticks, in seconds.
DEFAULT_DELIVERY_INTERVAL_SECONDS = 2.0
#: How long since a runner's, or a host's, last contact it still reads online, in seconds.
DEFAULT_RUNNER_OFFLINE_AFTER_SECONDS = 300
#: How old a runner's or a host's subscription usage reading may grow before it reads stale, in seconds.
DEFAULT_RUNNER_USAGE_STALE_AFTER_SECONDS = 900
#: How long a hub sign-in session stays valid with no activity, in seconds — a generous working-day window.
DEFAULT_SESSION_IDLE_SECONDS = 86400
#: The cap on a hub sign-in session's lifetime regardless of activity, in seconds — thirty days.
DEFAULT_SESSION_MAX_AGE_SECONDS = 2592000
#: The ``[node_defaults]`` a hub node falls back to where its graph authored no value: its kick-back cap, its
#: pending-poll interval and timeout in seconds, how many cut-off turns in a row escalate a visit, and the least
#: interval, in seconds, a parked visit is polled at.
DEFAULT_NODE_BOUNCE_CAP = 5
DEFAULT_NODE_POLL_INTERVAL_SECONDS = 30
DEFAULT_NODE_POLL_TIMEOUT_SECONDS = 10800
DEFAULT_NODE_STUCK_TURNS = 3
DEFAULT_NODE_PARK_FLOOR_SECONDS = 120
DEFAULT_NODE_CI_RERUNS = 1
DEFAULT_FOLLOW_LATEST = False
DEFAULT_CLOSE_FORGE_WRITES_ENABLED = True
