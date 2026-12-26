#!/usr/bin/env bash
# scripts/migration-paths-changed.sh — does a pull request touch anything the two-backend migration proof covers?
#
# Usage: migration-paths-changed.sh <base> <head>
#
# Prints `true` when <base>...<head> changes one of the paths below, and `false` otherwise. pr.yml reads it to decide
# whether migration-backends.yml runs. Broad files (pyproject.toml, uv.lock, conftest.py, mise.toml) are left out: the
# nightly run catches drift from them, and listing them would put PostgreSQL on most pull requests.
# tests/guards/test_migration_paths_changed.py holds the list to the direct `tests.support` imports of the migration
# trees and the fixtures package, and to the tests outside the trees that take a fixture; the nightly run covers what
# those import further.
set -euo pipefail

base="${1:?usage: migration-paths-changed.sh <base> <head>}"
head="${2:?usage: migration-paths-changed.sh <base> <head>}"

paths=(
  # Each store's revisions, environment, colocated tests and schema.
  src/winter_fleet/hub/store/migrations
  src/winter_fleet/runner/store/migrations
  src/winter_fleet/hub/store/schema.py
  src/winter_fleet/runner/store/schema.py
  # Shared migration code, the engine it builds, where each tree lives, and the column type the schemas and revisions use.
  src/winter_fleet/foundation/store/migrations.py
  src/winter_fleet/foundation/store/engine.py
  src/winter_fleet/hub/store/__init__.py
  src/winter_fleet/runner/store/__init__.py
  src/winter_fleet/foundation/store/utc.py
  # The fixtures, and the support modules they and the two migration trees import directly.
  tests/support/migrations
  tests/support/config_inputs.py
  tests/support/revision_age.py
  tests/support/runner_fakes.py
  tests/support/runner_scope_seeding.py
  tests/support/scaffolding.py
  # Tests outside the migration trees that take the backend-selecting fixtures.
  tests/component/test_store_backend_fixtures.py
  tests/component/runner/store/test_host_lock_store.py
  tests/component/runner/store/test_shell_start_ticks.py
  tests/component/hub/store/internal/test_chunk_events_store_keyset.py
  tests/component/hub/store/internal/test_host_order.py
  # Gate wiring.
  .github/workflows/pr.yml
  .github/workflows/migration-backends.yml
  scripts/conditional-proof-result.sh
  scripts/migration-paths-changed.sh
  scripts/postgres-migration-fixtures.sh
)

status=0
git diff --quiet "$base...$head" -- "${paths[@]/#/:(top)}" || status=$?
case "$status" in
  0) echo false ;;
  1) echo true ;;
  *) exit "$status" ;;
esac
