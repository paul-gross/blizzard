# The blizzard hub container image — the public distribution artifact a stranger
# `docker compose up`s. Built from the release wheel (`mise run build` /
# `scripts/build-wheel.sh`), which already embeds both Angular frontends and both
# migration trees, so this image carries no Node and no separate frontend tier.
#
# Build (from the repo root, after `mise run build` has populated dist/ and
# `scripts/export-requirements.sh <version> <wheel> --extra postgres --no-project`
# has written dist/winter-fleet-<version>-requirements-pg.txt):
#   docker build -f packaging/docker/Dockerfile -t blizzard-hub:local .
#
# See packaging/docker/README.md for the mounts, env vars, and the ordered
# entrypoint steps (migrate before host — `bzh:manual-migrations`).
FROM python:3.12-slim

# ca-certificates: TLS to a real forge/work-source origin and (when configured)
# a postgres server requiring a verified certificate.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Non-root: the daemon runs as `blizzard`, owning the one durable-state mount.
RUN groupadd --system blizzard \
    && useradd --system --gid blizzard --create-home --home-dir /home/blizzard blizzard \
    && mkdir -p /var/lib/blizzard/hub \
    && chown -R blizzard:blizzard /var/lib/blizzard

# The locked dependency set (uv.lock, exported hashed with the `postgres` extra so the
# store URL is a real choice, not just a declared one — bzh:sql-portable), then the
# wheel on top of it. scripts/export-requirements.sh writes the file without its
# project line: the wheel here is the build's own, installed without resolving anything.
COPY dist/winter_fleet-*.whl /tmp/
COPY dist/winter-fleet-*-requirements-pg.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements.txt \
    && pip install --no-cache-dir --no-deps /tmp/winter_fleet-*.whl \
    && rm -f /tmp/winter_fleet-*.whl /tmp/requirements.txt

COPY packaging/docker/entrypoint.sh /usr/local/bin/blizzard-hub-entrypoint
RUN chmod +x /usr/local/bin/blizzard-hub-entrypoint

USER blizzard
WORKDIR /var/lib/blizzard/hub

# The single documented mount for everything durable — store (sqlite default),
# signing keys, and the config file (packaging/docker/README.md).
VOLUME ["/var/lib/blizzard/hub"]

# No ENV defaults for the hub's root, bind host or log format: each is read under
# a Winter name and a deprecated Blizzard name, and a default declared here under
# either one would override an operator supplying the other. The entrypoint
# applies WH_DIR=/var/lib/blizzard/hub, WH_HOST=0.0.0.0 and WH_LOG_FORMAT=json
# only when neither name is set.

EXPOSE 8421

# No curl in the base image — a stdlib request keeps the image lean. Resolves the
# port through the listener's own pair at healthcheck time — WH_PORT, then
# BZ_HUB_PORT, then 8421 — so an operator override under either name is probed
# where the daemon listens, without editing the image.
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=5 \
    CMD python3 -c "import os, urllib.request as u; e = os.environ; u.urlopen('http://127.0.0.1:' + e.get('WH_PORT', e.get('BZ_HUB_PORT', '8421')) + '/api/health', timeout=2)"

ENTRYPOINT ["/usr/local/bin/blizzard-hub-entrypoint"]
