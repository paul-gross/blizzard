#!/usr/bin/env bash
# The local equivalent of the PR-to-master merge gate.
#
# Runs exactly the checks the `pr` GitHub Actions workflow runs, in one command,
# so an agent or human can reproduce the gate before pushing:
#   ruff format --check · ruff check · import boundaries · pyright · dprint check · Vale prose lint ·
#   structural gate (ast-grep scan + test) · repo-path pointers · restatement sweep · pytest (unit + component) · OpenAPI
#   spec drift · compatibility against supported releases · change notes · flag lifecycle · playwright static · eslint · vitest · web
#   structural gate · bundle composition · story render · generated-client drift
#
# Invoke as `mise run gate` or `./scripts/ci-gate.sh`. Frontend steps run live
# against the Angular workspace at $WEB_DIR, guarded only so a checkout without
# it (e.g. a stripped-down clone) still gets a green no-op. The restatement sweep reads the
# sibling `../blizzard-context` and `../blizzard-mock` checkouts, which must be present.
set -euo pipefail

cd "$(dirname "$0")/.."
WEB_DIR="${WEB_DIR:-web}"

step() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }

step "Fleet client acceptance (fleet-cli:full)"
./scripts/fleet-cli-check full

# --- Python quality (bzh:python-toolchain) ----------------------------------
step "ruff format --check ."
uv run ruff format --check .

step "ruff check ."
uv run ruff check .

step "import boundaries (blizzard:import-boundaries): mise run import-boundaries"
mise run import-boundaries

step "pyright"
uv run pyright

# --- Markdown format (blizzard:markdown-format) -------------------------------
step "markdown format: dprint check"
mise x dprint@0.55.2 -- dprint check

# --- Vale prose lint (bzh:comment-locality) -----------------------------------
step "process-reference and change-history prose lint (blizzard:process-ref-lint): vale scan, then the route-clause fixtures"
mise run process-ref-lint

# --- Structural gate (contracts/ast-grep/) -----------------------------------
step "structural gate (blizzard:structural-gate): ast-grep scan"
mise run structural-gate

# --- Repo-path pointers in Python prose (blizzard:pointer-check) -------------
step "repo-path pointers (blizzard:pointer-check): mise run pointer-check"
mise run pointer-check

# --- One-home census (blizzard:restatement-sweep) ----------------------------
step "restatement sweep (blizzard:restatement-sweep): mise run restatement-check"
mise run restatement-check

# --- Playwright package: tsc + eslint + wire-type drift (blizzard:playwright-check) ------
step "playwright static: mise run playwright-check"
mise run playwright-check

# --- Python tests: unit + component tiers -----------------------------------
step "pytest (unit + component tiers, parallel)"
uv run pytest -n auto

step "runner refusal aggregate coverage census"
uv run python -m tests.support.aggregate_census

# --- OpenAPI spec drift (bzh:generated-client, the Python half) --------------
# Regenerate the committed specs and fail on any difference. The frontend's
# openapi-ts client is generated from these; keeping them exact is what makes
# client drift impossible by construction.
step "OpenAPI spec drift: winter-fleet-export-openapi + git diff openapi/"
uv run winter-fleet-export-openapi --out-dir openapi >/dev/null
if ! git diff --quiet -- openapi/; then
  echo "ERROR: openapi/ differs from what's staged (working tree vs index, not vs the last commit)." >&2
  echo "        Run 'mise run export-openapi', then 'git add openapi/' to stage the regenerated specs." >&2
  git --no-pager diff -- openapi/ >&2
  exit 1
fi
echo "OK: committed OpenAPI specs match the exporter."

# --- Contract document drift --------------------------------------------------
# Regenerate the committed store schema documents and fail on any difference.
step "contract drift: winter-fleet-export-contracts + git diff contracts/"
uv run winter-fleet-export-contracts --out-dir contracts >/dev/null
if ! git diff --quiet -- contracts/; then
  echo "ERROR: contracts/ differs from what's staged (working tree vs index, not vs the last commit)." >&2
  echo "        Run 'mise run export-contracts', then 'git add contracts/' to stage the regenerated documents." >&2
  git --no-pager diff -- contracts/ >&2
  exit 1
fi
# `git diff` ignores a document the exporter wrote that was never added.
if [ -n "$(git ls-files --others --exclude-standard -- contracts/)" ]; then
  echo "ERROR: the exporter wrote contract documents that are not tracked:" >&2
  git ls-files --others --exclude-standard -- contracts/ >&2
  echo "        Run 'mise run export-contracts', then 'git add contracts/'." >&2
  exit 1
fi
echo "OK: committed contract documents match the exporter."

# --- compatibility against the supported releases (bzh:released-surface-additive) ---
step "compatibility: mise run compat"
mise run compat

# --- change notes: changes/ holds only well-formed notes --------------------
step "change notes: mise run change-notes"
mise run change-notes

step "flag lifecycle: mise run flag-lifecycle pr"
mise run flag-lifecycle pr

# --- Frontend: eslint + vitest + structural gate + story render + generated-client drift ---
# $WEB_DIR is the Angular workspace with `npm run lint` (eslint, including the
# `max-lines` ceiling), `npm run test` (vitest), `npm run structural-gate`
# (the real-timer, kit-floor, and retired-board-control sweeps), `npm run story-render`
# (type-checks the stories, builds the workshop, renders every story in headless Chromium), and
# `npm run generate:client` (openapi-ts codegen of the committed client).
# Guarded so a checkout without $WEB_DIR is still a green no-op.
if [ -f "$WEB_DIR/package.json" ]; then
  # `npm ci` wipes node_modules and reinstalls even when nothing changed —
  # minutes on a cold cache. The install is a pure function of the lockfile, so
  # a stamp of its hash (written only after a successful install, and gone
  # whenever node_modules is) makes the skip exactly as trustworthy as the
  # install it skips. The stamp is shared with scripts/build-wheel.sh. An
  # out-of-band `npm install` that changes node_modules without changing the
  # lockfile is not detected — delete $WEB_DIR/node_modules to force a reinstall.
  step "npm ci ($WEB_DIR) — skipped when node_modules already matches the lockfile"
  LOCK_HASH="$(sha256sum "$WEB_DIR/package-lock.json" | cut -d' ' -f1)"
  STAMP="$WEB_DIR/node_modules/.package-lock-hash"
  if [ -f "$STAMP" ] && [ "$(cat "$STAMP")" = "$LOCK_HASH" ]; then
    echo "OK: node_modules matches package-lock.json — skipping npm ci."
  else
    ( cd "$WEB_DIR" && npm ci )
    printf '%s' "$LOCK_HASH" > "$STAMP"
  fi

  step "eslint ($WEB_DIR)"
  ( cd "$WEB_DIR" && npm run lint )

  step "vitest ($WEB_DIR)"
  ( cd "$WEB_DIR" && npm run test )

  step "structural gate ($WEB_DIR) (web:structural-gate)"
  ( cd "$WEB_DIR" && npm run structural-gate )

  step "bundle composition ($WEB_DIR) (web:bundle-composition)"
  ( cd "$WEB_DIR" && npm run bundle-check )

  step "story render ($WEB_DIR) (web:story-render)"
  ( cd "$WEB_DIR" && npm run story-render )

  step "generated-client drift ($WEB_DIR): openapi-ts codegen + git diff"
  ( cd "$WEB_DIR" && npm run generate:client >/dev/null )
  if ! git diff --quiet -- "$WEB_DIR"; then
    echo "ERROR: $WEB_DIR differs from what's staged (working tree vs index, not vs the last commit)." >&2
    echo "        Run 'npm run generate:client' in $WEB_DIR, then stage the regenerated client." >&2
    git --no-pager diff --stat -- "$WEB_DIR" >&2
    exit 1
  fi
  echo "OK: committed generated client matches the exported specs."
else
  step "PENDING (P5 frontend builder): no $WEB_DIR/package.json — eslint, vitest, and generated-client drift are no-ops until the web workspace lands."
fi

step "Gate passed."
