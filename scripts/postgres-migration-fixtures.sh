#!/usr/bin/env bash
# scripts/postgres-migration-fixtures.sh — the two-backend migration proof (blizzard:postgres-migration-fixtures).
#
# Usage: postgres-migration-fixtures.sh [census|backends]
#
#   census    both complete shipped migration trees under the migration census
#   backends  backend-selecting cases outside those trees
# Both passes refuse skipped backend cases.
#
# With no argument both passes run, the second even when the first fails. Both run on SQLite and on the
# PostgreSQL server BLIZZARD_TEST_POSTGRES_URL names, retired revisions included.
set -euo pipefail

pass="${1:-all}"
case "$pass" in
  all | census | backends) ;;
  *)
    echo "usage: postgres-migration-fixtures.sh [census|backends]" >&2
    exit 2
    ;;
esac

cd "$(dirname "$0")/.."
export BLIZZARD_TEST_STORE_BACKEND=both BLIZZARD_RUN_RETIRED_MIGRATION_TESTS=1

trees=(src/winter_fleet/{hub,runner}/store/migrations/tests/)

census() {
  uv run --extra postgres pytest -n auto --migration-census --refuse-store-backend-skips "${trees[@]}"
}

backends() {
  # pytest's testpaths names both roots explicitly, so deselect their node IDs rather than ignoring traversal.
  uv run --extra postgres pytest -n auto -m store_backends --refuse-store-backend-skips "${trees[@]/#/--deselect=}"
}

status=0
if [ "$pass" != backends ]; then census || status=1; fi
if [ "$pass" != census ]; then backends || status=1; fi
exit "$status"
