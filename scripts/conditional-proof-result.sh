#!/usr/bin/env bash
# scripts/conditional-proof-result.sh — did every conditional proof behind one required check hold?
#
# Usage: conditional-proof-result.sh (<proof> <detection result> <changed> <proof result>)...
#
# A proof holds when its detection job succeeded and the proof either succeeded, or was skipped while the detection
# reported `false`. Every proof is judged, so one that holds never masks another that does not.
set -euo pipefail

if [ "$#" -eq 0 ] || [ $(($# % 4)) -ne 0 ]; then
  echo "usage: conditional-proof-result.sh (<proof> <detection result> <changed> <proof result>)..." >&2
  exit 2
fi

status=0
while [ "$#" -gt 0 ]; do
  proof="$1" detection="$2" changed="$3" result="$4"
  shift 4
  if [ "$detection" != success ]; then
    echo "::error::$proof: change detection finished '$detection'"
    status=1
  elif [ "$result" != success ] && { [ "$result" != skipped ] || [ "$changed" != false ]; }; then
    echo "::error::$proof finished '$result' (paths changed: '$changed')"
    status=1
  fi
done
exit "$status"
