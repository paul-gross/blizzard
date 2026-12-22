#!/usr/bin/env bash
# scripts/sign-image.sh — keyless signature of a pushed image and each platform
# manifest under it, tried up to four times. A signature depends on Sigstore and
# the registry both answering, and either can fail for a moment; a release run
# cannot be rerun, so one such failure would spend its version. Signing again is
# safe: a manifest signed by an earlier attempt gains one more valid signature.
#
# Usage: sign-image.sh <image>@sha256:<digest>
set -euo pipefail

image="${1:?usage: sign-image.sh <image>@sha256:<digest>}"
[[ "$image" =~ @sha256:[0-9a-f]{64}$ ]] || { echo "not an image digest reference: $image" >&2; exit 2; }

max_attempts=4
backoff_seconds=15
for ((attempt = 1; ; attempt++)); do
  cosign sign --yes --recursive "$image" && exit 0
  if ((attempt >= max_attempts)); then
    echo "signing failed on all $max_attempts attempts" >&2
    exit 1
  fi
  echo "signing failed on attempt $attempt/$max_attempts — retrying in ${backoff_seconds}s" >&2
  sleep "$backoff_seconds"
  backoff_seconds=$((backoff_seconds * 2))
done
