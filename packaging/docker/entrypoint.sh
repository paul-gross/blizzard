#!/bin/sh
# The hub container's ordered boot: scaffold-if-absent, then migrate, then serve
# — three distinct steps, never collapsed into one (`bzh:manual-migrations`). The
# daemon's own startup path carries no migrate call; this entrypoint is the only
# place that ever runs one, mirroring packaging/systemd/blizzard-hub.service's
# ExecStartPre.
#
# Scaffolding is conditional (a fresh empty volume has no config yet) so a
# re-created container against an already-initialized volume never re-scaffolds —
# an unconditional `init` would migrate twice and blur the ordering this
# entrypoint exists to keep literal.
#
# An explicit command (`docker run <image> <cmd>...` / `docker compose run
# hub <cmd>...`) bypasses the default boot sequence entirely and execs that
# command instead — the standard entrypoint escape hatch, and what
# `docs/rollback.md` uses to run a one-off `migrate --down` without booting the
# daemon. No args (the normal `docker compose up` path) keeps the three-step
# ordering exactly as before.
#
# Every setting is read under its Winter name (`WH_*`) first, then its
# deprecated Blizzard name (`BZ_*`). An image default applies only when neither
# name is supplied, so an operator still passing only `BZ_HUB_PORT`/`BZ_HUB_DIR`
# is never overridden by a default under the new name. A pair set to two
# different values is left for the daemon, which refuses to start naming both.
set -eu

# The image defaults, applied only when neither alias is set.
default() {
    eval "_new_set=\${$1+x} _old_set=\${$2+x}"
    if [ -z "$_new_set" ] && [ -z "$_old_set" ]; then
        export "$1=$3"
    fi
}
default WH_DIR BZ_HUB_DIR /var/lib/blizzard/hub
default WH_HOST BZ_HUB_HOST 0.0.0.0
default WH_LOG_FORMAT BZ_LOG_FORMAT json

if [ "$#" -gt 0 ]; then
    exec "$@"
fi

hub_dir="${WH_DIR-$BZ_HUB_DIR}"

# A file-only bind mount leaves an empty placeholder at its target inside the
# volume. A volume first mounted under one config name therefore keeps a
# zero-byte file of that name beside the config mounted under the other now;
# that placeholder is no config, and left in place it would disagree with the
# real one. A placeholder that cannot be removed (itself bind-mounted) is left.
drop_placeholder() {
    if [ -s "$hub_dir/$1" ] && [ -f "$hub_dir/$2" ] && [ ! -s "$hub_dir/$2" ]; then
        rm -f "$hub_dir/$2" 2>/dev/null || true
    fi
}
drop_placeholder winter-hub.toml blizzard-hub.toml
drop_placeholder blizzard-hub.toml winter-hub.toml

if [ ! -f "$hub_dir/winter-hub.toml" ] && [ ! -f "$hub_dir/blizzard-hub.toml" ]; then
    winter-fleet hub init "$hub_dir"
fi
winter-fleet hub migrate --dir "$hub_dir"
exec winter-fleet hub host --dir "$hub_dir"
