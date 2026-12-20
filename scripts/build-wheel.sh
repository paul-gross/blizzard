#!/usr/bin/env bash
# The one build entrypoint.
#
# Turns the source tree into the single distributable wheel and proves it:
#   1. builds both Angular apps and writes their output into the wheel-embed
#      assets dir (src/winter_fleet/static/{hub,runner});
#   2. builds the wheel (uv build --wheel), which embeds those assets plus both
#      Alembic migration trees;
#   3. verifies the wheel actually contains the embedded frontend assets, each
#      naming the product and its role before any script runs; and
#   4. installs the wheel into a clean, node-free virtualenv — its dependencies from
#      the hashed export of uv.lock, as the image installs them — and runs
#      `winter-fleet --version`, proving the released artifact needs no Node at
#      install or runtime.
#
# Invoke as `mise run build` or `./scripts/build-wheel.sh`. Both CI (the tag-v*
# build job) and a human building locally use this same entrypoint.
#
# Optional env:
#   BLIZZARD_VERSION   override the wheel version (dev builds, tag releases).
#                      When unset the version in pyproject.toml is used as-is.
set -euo pipefail

cd "$(dirname "$0")/.."
REPO_ROOT="$(pwd)"

WEB_DIR="${WEB_DIR:-web}"
HUB_ASSETS="src/winter_fleet/static/hub"
RUNNER_ASSETS="src/winter_fleet/static/runner"

log() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
fail() { printf '\n\033[1;31m==> FAIL: %s\033[0m\n' "$*" >&2; exit 1; }

# --- 1. build the two Angular apps into the wheel-embed assets dir -----------
#
# Declared interface (the P5 frontend builder owns the Angular workspace; the
# integrate step reconciles the exact paths/script names): the workspace lives
# at $WEB_DIR and exposes `npm run build`, whose configured Angular outputPaths
# write the compiled hub app into $HUB_ASSETS and the runner app into
# $RUNNER_ASSETS (see src/winter_fleet/static/README.md). Until that workspace lands
# the committed placeholder index.html in each dir is the embedded asset, and
# this step is a clearly-labeled no-op so the build stays green.
if [ -f "$WEB_DIR/package.json" ]; then
  log "Building both Angular apps ($WEB_DIR) into the wheel-embed assets dir"
  # `npm ci` wipes node_modules — under a live feature env's dev servers and Storybook. Skip it when the lockfile-hash
  # stamp shared with scripts/ci-gate.sh matches. An out-of-band `npm install` that leaves the lockfile unchanged is
  # not detected — delete $WEB_DIR/node_modules to force a clean install. CI starts with no node_modules, so it always
  # installs.
  LOCK_HASH="$(sha256sum "$WEB_DIR/package-lock.json" | cut -d' ' -f1)"
  STAMP="$WEB_DIR/node_modules/.package-lock-hash"
  if [ -f "$STAMP" ] && [ "$(cat "$STAMP")" = "$LOCK_HASH" ]; then
    echo "OK: node_modules matches package-lock.json — skipping npm ci."
  else
    ( cd "$WEB_DIR" && npm ci )
    printf '%s' "$LOCK_HASH" > "$STAMP"
  fi
  ( cd "$WEB_DIR" && npm run build )
  # Fail loud if the build did not actually populate the embed dirs — a silent
  # empty static tree would ship a placeholder wheel while claiming a real one.
  for d in "$HUB_ASSETS" "$RUNNER_ASSETS"; do
    if [ ! -f "$REPO_ROOT/$d/index.html" ]; then
      echo "ERROR: '$WEB_DIR' build did not write an index.html into $d" >&2
      exit 1
    fi
  done
else
  log "PENDING (P5 frontend builder): no $WEB_DIR/package.json — shipping the committed placeholder frontend assets. Real Angular bundles embed here once the web workspace lands."
fi

# --- version override (dev builds / tag releases / local builds) ------------
#
# With BLIZZARD_VERSION set, the caller owns the version — that is how CI stamps
# the next-train dev version and how a tag release stamps the tag. Both workflow
# callers always set it.
#
# With it unset — a local `mise run build` — derive one instead of shipping
# pyproject's bare version. A local build otherwise produces a wheel whose
# version is identical to every other local build, so the daemon it installs
# cannot say which commit it is running and a redeploy is indistinguishable from
# a no-op at every HTTP surface. The dogfood runner is installed exactly this
# way. A PEP 440 local segment (`+g<sha>`) carries the commit without disturbing
# the release version it is built from, and `.dirty` marks a tree with
# uncommitted changes so a stamp never claims a commit it is not. The `g` keeps
# the segment non-numeric: PEP 440 reads an all-digit one as a number, so a sha
# with a leading zero would lose it from the wheel filename but not from the
# installed metadata.
EFFECTIVE_VERSION="${BLIZZARD_VERSION:-}"
# Metadata readers return the literal Version field, while wheel filenames
# normalize prereleases. Stamp the PEP 440 spelling so the running daemon and
# the wheel filename report the same candidate version.
EFFECTIVE_VERSION="${EFFECTIVE_VERSION/-rc./rc}"
if [ -z "$EFFECTIVE_VERSION" ] && git rev-parse --git-dir >/dev/null 2>&1; then
  BASE_VERSION="$(python3 -c "import tomllib; print(tomllib.load(open('pyproject.toml','rb'))['project']['version'])")"
  if SHA="$(git rev-parse --short=9 HEAD 2>/dev/null)"; then
    LOCAL_SEGMENT="g${SHA}"
  else
    LOCAL_SEGMENT=unknown
  fi
  if [ -n "$(git status --porcelain 2>/dev/null)" ]; then
    LOCAL_SEGMENT="${LOCAL_SEGMENT}.dirty"
  fi
  EFFECTIVE_VERSION="${BASE_VERSION}+${LOCAL_SEGMENT}"
  log "Local build — deriving wheel version -> $EFFECTIVE_VERSION"
fi

restore_version() { :; }
trap 'restore_version' EXIT
if [ -n "$EFFECTIVE_VERSION" ]; then
  BLIZZARD_VERSION="$EFFECTIVE_VERSION"
  log "Overriding wheel version -> $BLIZZARD_VERSION"
  cp pyproject.toml pyproject.toml.bak
  restore_version() { mv -f pyproject.toml.bak pyproject.toml 2>/dev/null || true; }
  # Rewrite only the [project] version line (the first `version = "..."`).
  python3 - "$BLIZZARD_VERSION" <<'PY'
import re, sys
v = sys.argv[1]
p = "pyproject.toml"
s = open(p).read()
s, n = re.subn(r'(?m)^version = "[^"]*"', f'version = "{v}"', s, count=1)
assert n == 1, "could not find a [project] version line to override"
open(p, "w").write(s)
PY
fi

# --- 2. build the wheel ------------------------------------------------------
log "Building the wheel (uv build --wheel)"
rm -rf dist
uv build --wheel
WHEEL="$(ls dist/winter_fleet-*.whl)"
log "Built $WHEEL"
# The version override is only for the build; `uv export --locked` (step 4) needs the
# pyproject.toml the lock was written for.
restore_version

# --- 3. verify the wheel contains the embedded frontend assets --------------
log "Verifying the wheel embeds the frontend assets"
python3 - "$WHEEL" <<'PY'
import sys, zipfile
wheel = sys.argv[1]
names = zipfile.ZipFile(wheel).namelist()
required = [
    "winter_fleet/static/hub/index.html",
    "winter_fleet/static/runner/index.html",
    "winter_fleet/wire/window.toml",
]
missing = [r for r in required if r not in names]
if missing:
    print(f"ERROR: wheel {wheel} is missing embedded assets: {missing}", file=sys.stderr)
    sys.exit(1)
# Each embedded page names the product and its role before any script runs, which a placeholder page does not.
for role in ("hub", "runner"):
    page = zipfile.ZipFile(wheel).read(f"winter_fleet/static/{role}/index.html").decode()
    if f"<title>Winter Fleet {role}" not in page or f"Loading Winter Fleet {role}" not in page:
        print(f"ERROR: wheel {wheel} embeds a {role} page that does not name Winter Fleet {role}", file=sys.stderr)
        sys.exit(1)
# The wheel must also carry both migration trees (offline `init`/`migrate`).
migs = [n for n in names if "store/migrations/versions/" in n and n.endswith(".py") and "__init__" not in n]
if not any("hub/" in m for m in migs) or not any("runner/" in m for m in migs):
    print(f"ERROR: wheel {wheel} is missing a migration tree: {migs}", file=sys.stderr)
    sys.exit(1)
print(f"OK: wheel embeds frontend assets and both migration trees ({len(names)} members)")
PY

# --- 4. install into a clean, node-free venv and run the binary -------------
# The venv is built with the system python only; no Node is installed or on its
# PATH, proving the released artifact runs with zero Node dependency.
log "Installing the wheel into a clean virtualenv and running winter-fleet --version"
VENV="$(mktemp -d)/venv"
python3 -m venv "$VENV"
"$VENV/bin/pip" install --quiet --upgrade pip
# The install an operator runs: the locked set, every package hash-checked, then the
# wheel itself (scripts/export-requirements.sh).
WHEEL_VERSION="$(basename "$WHEEL" | cut -d- -f2)"
REQUIREMENTS="$(dirname "$VENV")/requirements.txt"
./scripts/export-requirements.sh "$WHEEL_VERSION" "$WHEEL" --no-project > "$REQUIREMENTS"
"$VENV/bin/pip" install --quiet --require-hashes -r "$REQUIREMENTS"
"$VENV/bin/pip" install --quiet --no-deps "$WHEEL"
# Assert, don't just print: the binary must report the version this wheel was built
# as. `winter_fleet.__version__` reads installed package metadata, so a build that stamps
# pyproject.toml and a binary that answers with something else means the two have come
# apart — which is exactly how a hardcoded `__version__ = "0.1.0"` went unnoticed
# through every dev build and every release, misreporting `winter-fleet --version`, both
# daemons' /api/health, and both OpenAPI documents.
# From the wheel's own filename, not from $BLIZZARD_VERSION: the filename carries the
# PEP 427-normalized version, which is what package metadata — and so the binary —
# reports back.
REPORTED="$("$VENV/bin/winter-fleet" --version)"
EXPECTED="winter-fleet, version $WHEEL_VERSION"
log "$REPORTED"
[ "$REPORTED" = "$EXPECTED" ] || fail "wheel reports '$REPORTED', expected '$EXPECTED'"
# The daemon aliases must be installed console scripts too.
test -x "$VENV/bin/blizzard"
test -x "$VENV/bin/blizzard-hub"
test -x "$VENV/bin/blizzard-runner"
rm -rf "$(dirname "$VENV")"

log "Build OK: $WHEEL is a self-contained, node-free distributable."
