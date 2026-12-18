#!/usr/bin/env bash
# Report a pushed release image whose GitHub Release did not follow, so the version is treated as spent.
#
# Usage: scripts/release-image-spent.sh <image-digest> <image-refs>
#
#   <image-digest>  the pushed manifest-list digest, `sha256:<64 hex>`; empty when nothing was pushed.
#   <image-refs>    the pushed image references, one per line, as `build` derived them.
#
# Writes the digest and every moved alias as workflow errors and, when GITHUB_STEP_SUMMARY is set, to the job summary
# with the recovery the release contract prescribes. Exits 0: it reports a failure, it never repairs one.
set -euo pipefail

[ "$#" -eq 2 ] || { echo "usage: $0 <image-digest> <image-refs>" >&2; exit 2; }
DIGEST="$1"
REFS="$2"

if [ -z "$DIGEST" ]; then
  echo "no image was pushed; nothing is spent"
  exit 0
fi

{
  echo "## Image pushed without a release"
  echo
  echo "The image \`$DIGEST\` was pushed and no GitHub Release follows. The version is spent: keep deployments pinned"
  echo "to the last verified digest, inspect these floating tags before deploying again, and cut a new version or the"
  echo "next candidate. Never rerun publication or reuse the tag."
  echo
  while IFS= read -r ref; do
    if [ -n "$ref" ]; then echo "- \`$ref\` → \`$DIGEST\`"; fi
  done <<< "$REFS"
} | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"

echo "::error::image $DIGEST was pushed without a release; the version is spent"
while IFS= read -r ref; do
  if [ -n "$ref" ]; then echo "::error::moved $ref to $DIGEST"; fi
done <<< "$REFS"
exit 0
