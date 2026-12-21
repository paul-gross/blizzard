#!/usr/bin/env bash
# blizzard:image-smoke — builds the wheel + the hub container image, boots it on
# an empty data volume, and asserts the acceptance criteria a unit test cannot
# reach: non-root uid, the postgres driver importable, the store at
# head *before* the daemon serves, and a live GET /api/health + GET /api/ready.
#
# Runs in CI on every pull request (upper-tiers.yml); the multi-arch GHCR publish leg is not
# proved here. Requires a reachable docker daemon; errors
# with a clear message rather than a docker CLI stack trace when there isn't one.
#
# Invoke as `mise run image-smoke` or `./scripts/image-smoke.sh`.
set -euo pipefail

cd "$(dirname "$0")/.."

log() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
fail() { printf '\033[1;31mFAIL: %s\033[0m\n' "$*" >&2; exit 1; }

if ! docker info >/dev/null 2>&1; then
  fail "no reachable docker daemon — image-smoke needs 'docker build'/'docker run'. Start Docker and re-run."
fi

IMAGE_TAG="blizzard-hub:image-smoke"
# A named volume, not a host bind-mount: the image's `chown` (Dockerfile, before its
# `VOLUME` line) only seeds a fresh **named** volume's ownership — a host directory
# keeps the host uid, which the non-root `blizzard` user then can't write to.
DATA_VOLUME="blizzard-image-smoke-data-$$"
CONTAINER="blizzard-image-smoke-$$"
LEGACY_VOLUME="blizzard-image-smoke-legacy-$$"
LEGACY_CONTAINER="blizzard-image-smoke-legacy-$$"
LEGACY_HOST_PORT="18422"
HOST_PORT="18421"
# A custom root and port under their Winter names only: the entrypoint must
# scaffold, migrate and serve there, and the healthcheck must probe the port the
# daemon actually listens on.
HUB_ROOT="/var/lib/blizzard/hub/custom-root"
HUB_PORT="9431"

cleanup() {
  docker rm -f "$CONTAINER" "$LEGACY_CONTAINER" >/dev/null 2>&1 || true
  docker volume rm "$DATA_VOLUME" "$LEGACY_VOLUME" >/dev/null 2>&1 || true
}
trap cleanup EXIT

log "Building the wheel (mise run build)"
./scripts/build-wheel.sh

log "Exporting the locked requirements the image installs from"
WHEEL="$(ls dist/winter_fleet-*.whl)"
WHEEL_VERSION="$(basename "$WHEEL" | cut -d- -f2)"
./scripts/export-requirements.sh "$WHEEL_VERSION" "$WHEEL" --extra postgres --no-project \
  > "dist/winter-fleet-${WHEEL_VERSION}-requirements-pg.txt"

log "Building the image ($IMAGE_TAG)"
docker build -f packaging/docker/Dockerfile -t "$IMAGE_TAG" .

log "Starting a container on an empty data volume (WH_DIR=$HUB_ROOT, WH_PORT=$HUB_PORT)"
docker volume create "$DATA_VOLUME" >/dev/null
docker run -d --name "$CONTAINER" \
  -e WH_DIR="$HUB_ROOT" \
  -e WH_PORT="$HUB_PORT" \
  -p "$HOST_PORT:$HUB_PORT" \
  -v "$DATA_VOLUME:/var/lib/blizzard/hub" \
  "$IMAGE_TAG" >/dev/null

log "Asserting the container runs as a non-root uid"
UID_IN_CONTAINER="$(docker exec "$CONTAINER" id -u)"
[ "$UID_IN_CONTAINER" != "0" ] || fail "container is running as uid 0 (root)"
echo "OK: uid=$UID_IN_CONTAINER"

log "Asserting the postgres driver is importable"
docker exec "$CONTAINER" python3 -c "import psycopg" || fail "psycopg not importable in the image"
echo "OK: psycopg importable"

log "Waiting for the daemon to report healthy"
READY=""
for _ in $(seq 1 30); do
  if READY="$(curl -fs "http://127.0.0.1:$HOST_PORT/api/ready" 2>/dev/null)"; then
    if [ "$(echo "$READY" | jq -r .ready)" = "true" ]; then
      break
    fi
  fi
  sleep 1
done
[ -n "$READY" ] || fail "GET /api/ready never responded"
[ "$(echo "$READY" | jq -r .ready)" = "true" ] || fail "GET /api/ready reported ready=false: $READY"
echo "OK: store at head before serving ($READY)"

log "Asserting GET /api/health is live"
HEALTH_STATUS="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$HOST_PORT/api/health")"
[ "$HEALTH_STATUS" = "200" ] || fail "GET /api/health returned $HEALTH_STATUS, expected 200"
echo "OK: /api/health 200"

log "Asserting the custom root holds the scaffolded config"
docker exec "$CONTAINER" test -s "$HUB_ROOT/winter-hub.toml" || fail "no winter-hub.toml under WH_DIR=$HUB_ROOT"
echo "OK: $HUB_ROOT/winter-hub.toml"

log "Asserting the container healthcheck probes the listener's port"
HEALTH=""
for _ in $(seq 1 30); do
  HEALTH="$(docker inspect -f '{{.State.Health.Status}}' "$CONTAINER")"
  [ "$HEALTH" = "healthy" ] && break
  sleep 1
done
[ "$HEALTH" = "healthy" ] || fail "container health is $HEALTH, expected healthy on WH_PORT=$HUB_PORT"
echo "OK: healthy"

# Waits for container $1 to report healthy, failing with $2 as the reason.
await_healthy() {
  local health=""
  for _ in $(seq 1 30); do
    health="$(docker inspect -f '{{.State.Health.Status}}' "$1")"
    [ "$health" = "healthy" ] && return 0
    sleep 1
  done
  fail "$2 (health is $health)"
}

log "Asserting a restart reuses the scaffolded config without a second init"
CONFIG_BEFORE="$(docker exec "$CONTAINER" sha256sum "$HUB_ROOT/winter-hub.toml")"
docker restart "$CONTAINER" >/dev/null
await_healthy "$CONTAINER" "the restarted container never became healthy"
[ "$CONFIG_BEFORE" = "$(docker exec "$CONTAINER" sha256sum "$HUB_ROOT/winter-hub.toml")" ] \
  || fail "the restart rewrote $HUB_ROOT/winter-hub.toml"
echo "OK: restarted on the same config"

log "Starting on a root that holds only blizzard-hub.toml, with the deprecated BZ_ names"
docker volume create "$LEGACY_VOLUME" >/dev/null
docker run --rm --entrypoint sh -v "$LEGACY_VOLUME:/var/lib/blizzard/hub" "$IMAGE_TAG" -c \
  "winter-fleet hub init $HUB_ROOT >/dev/null && mv $HUB_ROOT/winter-hub.toml $HUB_ROOT/blizzard-hub.toml"
docker run -d --name "$LEGACY_CONTAINER" \
  -e BZ_HUB_DIR="$HUB_ROOT" \
  -e BZ_HUB_PORT="$HUB_PORT" \
  -p "$LEGACY_HOST_PORT:$HUB_PORT" \
  -v "$LEGACY_VOLUME:/var/lib/blizzard/hub" \
  "$IMAGE_TAG" >/dev/null
await_healthy "$LEGACY_CONTAINER" "the container on the deprecated names never became healthy"
LEGACY_READY="$(curl -fs "http://127.0.0.1:$LEGACY_HOST_PORT/api/ready")" || fail "GET /api/ready failed on the deprecated names"
[ "$(echo "$LEGACY_READY" | jq -r .ready)" = "true" ] || fail "not ready on the deprecated names: $LEGACY_READY"
docker exec "$LEGACY_CONTAINER" test ! -e "$HUB_ROOT/winter-hub.toml" \
  || fail "a second config was scaffolded beside blizzard-hub.toml"
echo "OK: served from blizzard-hub.toml under BZ_HUB_DIR and BZ_HUB_PORT"

log "image-smoke OK: $IMAGE_TAG builds, boots non-root, and serves a ready hub."
