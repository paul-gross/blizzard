#!/usr/bin/env bash
# scripts/migration-paths-changed.sh — does a pull request touch anything the two-backend migration proof covers?
#
# Usage: migration-paths-changed.sh <base> <head>
#
# Prints `true` when <base>...<head> changes a listed path or a backend fixture test, and `false` otherwise.
# pr.yml uses it to decide whether migration-backends.yml runs. Broad files (pyproject.toml, uv.lock, mise.toml) are left out: the
# nightly run catches drift from them, and listing them would put PostgreSQL on most pull requests.
# tests/guards/test_migration_paths_changed.py holds the list to the direct `tests.support` imports of the migration
# trees and the fixtures package. The nightly run covers what those import further.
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
  0) ;;
  1) echo true; exit 0 ;;
  *) exit "$status" ;;
esac

# Match pytest filenames across all roots, including exemplars, without duplicating the testpaths list.
# Check whole changed test files on both sides: a body edit need not touch the fixture argument, and a removal
# leaves no reference at the head. Pytest owns precise selection; a mention here can only request an extra proof.
start=$(git merge-base "$base" "$head")
git diff --no-renames --name-only -z "$start" "$head" -- \
  ':(top,glob)**/test_*.py' ':(top,glob)**/*_test.py' ':(top,glob)**/conftest.py' | {
  mapfile -d '' -t changed
  if ((${#changed[@]} == 0)); then echo false; exit 0; fi
  # A test can request a wrapper or inherit an autouse fixture without naming the backend itself.
  declare -A sources=([conftest.py]=1)
  for file in "${changed[@]}"; do
    sources["$file"]=1
    while [[ "$file" == */* ]]; do
      file=${file%/*}
      sources["$file/conftest.py"]=1
    done
  done
  files=("${!sources[@]}")
  status=0
  git grep -qwE 'store_backend|store_selection|migrated_hub|runner_host' "$start" "$head" -- \
    "${files[@]/#/:(top,literal)}" || status=$?
  case "$status" in
    0) echo true ;;
    1) echo false ;;
    *) exit "$status" ;;
  esac
}
