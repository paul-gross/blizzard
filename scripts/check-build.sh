#!/usr/bin/env bash
# The quick static checks a change must pass before it is verified: formatting, lint, Markdown, prose, pointers,
# change notes and the fast type checks. The merge gate (.github/workflows/gate.yml) runs all of them and more.
#
# Reports only: it changes no tracked file. Every check runs even after one fails, a few at a time, and the summary
# comes last. Commit first: the change-note check reads the commits since origin/master.
#
# Invoke as `mise run check:build` or `./scripts/check-build.sh`.
set -uo pipefail

cd "$(dirname "$0")/.." || exit 1
export NO_COLOR=1

MAX_JOBS=4
LOGS="$(mktemp -d)"
trap 'rm -rf "$LOGS"' EXIT
names=()
fixes=()

# check <name> <how to fix it> <command...>
check() {
  local index="${#names[@]}"
  names+=("$1")
  fixes+=("$2")
  shift 2
  while [ "$(jobs -rp | wc -l)" -ge "$MAX_JOBS" ]; do wait -n; done
  (
    "$@" >"$LOGS/$index" 2>&1 </dev/null
    echo "$?" >"$LOGS/$index.status"
  ) &
}

# Installs a package's locked dependencies unless they are already in place, by the stamp scripts/ci-gate.sh writes.
npm_packages() {
  local dir="$1" hash stamp="$1/node_modules/.package-lock-hash"
  hash="$(sha256sum "$dir/package-lock.json" | cut -d' ' -f1)"
  if [ -f "$stamp" ] && [ "$(cat "$stamp")" = "$hash" ]; then return 0; fi
  (cd "$dir" && mise x -- npm ci) && printf '%s' "$hash" >"$stamp"
}

check "npm packages (web)" "(cd web && npm ci)" npm_packages web
check "npm packages (tests)" "(cd tests && npm ci)" npm_packages tests
wait

check "ruff format" "mise run format" mise x -- uv run ruff format --check .
check "ruff lint and import boundaries" "mise x -- uv run ruff check --fix . ; edit what remains, then: mise run lint" mise run lint
check "markdown format" "mise x dprint@0.55.2 -- dprint fmt" mise x dprint@0.55.2 -- dprint check
check "prose lint" "reword the lines listed, then: mise x -- vale --minAlertLevel=error --output=line ." \
  mise x -- vale --minAlertLevel=error --output=line .
check "web eslint" "(cd web && npm run lint -- --fix) ; edit what remains, then: mise run web-lint" mise run web-lint
check "web structural gate" "edit the lines listed, then: (cd web && npm run structural-gate)" \
  mise x -- npm --prefix web run structural-gate
check "repo-path pointers" "correct the paths listed, then: mise run pointer-check" mise run pointer-check
check "web types" "edit the lines listed, then: (cd web && npm run typecheck:fleet)" \
  mise x -- npm --prefix web run typecheck:fleet
check "playwright types" "edit the lines listed, then: (cd tests && npm run typecheck)" \
  mise x -- npm --prefix tests run typecheck
check "playwright eslint" "(cd tests && npm run lint -- --fix) ; edit what remains, then: (cd tests && npm run lint)" \
  mise x -- npm --prefix tests run lint
check "structural gate" "edit the lines listed, then: mise run structural-gate" mise run structural-gate
check "change notes" "add or correct the note as changes/README.md says, commit it, then: mise run change-notes" \
  mise run change-notes
wait

failed=0
summary=""
for index in "${!names[@]}"; do
  if [ "$(cat "$LOGS/$index.status" 2>/dev/null)" = 0 ]; then
    summary+="ok    ${names[$index]}"$'\n'
    continue
  fi
  failed=$((failed + 1))
  summary+="FAIL  ${names[$index]}"$'\n'"      fix: ${fixes[$index]}"$'\n'
  printf '\n==> %s failed; the end of its output:\n' "${names[$index]}"
  tail -n 30 "$LOGS/$index" | tail -c 1500
done

printf '\n==> check-build summary\n%s' "$summary"
if [ "$failed" -gt 0 ]; then
  echo "$failed of ${#names[@]} checks failed."
  exit 1
fi
echo "All ${#names[@]} checks passed."
