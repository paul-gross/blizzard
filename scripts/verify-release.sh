#!/usr/bin/env bash
# Prove a published release the way a stranger would: from outside, with no checkout.
#
# Usage: scripts/verify-release.sh <tag>
#
#   <tag>  `vX.Y.Z` or `vX.Y.Z-rc.N`, a release already published on c5xlabs/winter-fleet.
#
#   RELEASE_LOOKUP_REPO  where the tag and release page are read; defaults to
#                        c5xlabs/winter-fleet, which also holds the tags cut at paul-gross/blizzard.
#   RELEASE_NOTES_SHA256 when set, the SHA-256 the release body's UTF-8 bytes must have: a marked
#                        promotion publishes its candidate's verified notes unchanged.
#
# Needs `gh` (with the `attestation` command, 2.49 or later; 2.68 or later for a release carrying the
# Fleet clients, whose checks use `--source-digest` and `--source-ref`), `cosign`, `uv`, `curl`, and
# coreutils. It reads nothing from a checkout, so it runs when copied alone into an empty
# directory. It exits 1 on the first failed check, naming the check, and 2 on a usage error:
#
#   0. tagged tree          the tag's commit and complete root tree; a regular `fleet-cli-release.toml`
#                           of a known schema marks a release that also carries every client file
#   1. image                the image's signature, and its version tag resolving to the same digest
#   2. image attestations   the image's provenance, and each platform's bill of materials
#   3. attached files       the exact file set, SHA256SUMS covering every other file once, each file's
#                           provenance, the wheel's bill of materials, the requirements files' project
#                           line, and on a marked tree each client sidecar and each client file's
#                           provenance from this exact tag and commit
#   4. install              a fresh virtualenv synced from the release's requirements file
#   5. notes                with RELEASE_NOTES_SHA256 set, the release body hashes to exactly that digest
#
# Every signature and attestation is checked against the one publisher identity the tagged tree
# names — never the lookup repository, and never retried under another signer — so an artifact
# from any other workflow, the `edge` channel's included, cannot satisfy a check.
set -euo pipefail

LOOKUP="${RELEASE_LOOKUP_REPO:-c5xlabs/winter-fleet}"
NOTES_SHA256="${RELEASE_NOTES_SHA256:-}"
MARKER="fleet-cli-release.toml"
OIDC_ISSUER="https://token.actions.githubusercontent.com"
SPDX_PREDICATE="https://spdx.dev/Document/v2.3"
ROLES=(winter-hub winter-runner)
TARGETS=(x86_64-unknown-linux-musl aarch64-unknown-linux-musl x86_64-apple-darwin aarch64-apple-darwin)

# The first release signed, attested, and inventoried as the contract describes; an earlier
# tag is refused by name rather than failed on its first missing file.
FIRST_VERIFIABLE="0.2.0-rc.2"
# The commit that first made release.yml write `compat-breaks.json`: a tag carries the file
# exactly when its commit descends from this one, whatever its version number.
COMPAT_BREAKS_COMMIT="c46927dcb5850580e02668da6d16d09aabd74f9d"

usage() {
  echo "usage: $0 <tag>   (vX.Y.Z or vX.Y.Z-rc.N)" >&2
  exit 2
}

fail() {
  echo "FAIL [$1]: $2" >&2
  exit 1
}

# Orders X.Y.Z-rc.N below X.Y.Z, which `sort -V` does not: prints a key that compares as an integer.
version_key() {
  local v="$1" rc=999999
  if [[ "$v" =~ ^([0-9]+)\.([0-9]+)\.([0-9]+)(-rc\.([0-9]+))?$ ]]; then
    [ -n "${BASH_REMATCH[5]}" ] && rc="${BASH_REMATCH[5]}"
    printf '%d%06d%06d%06d\n' "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}" "${BASH_REMATCH[3]}" "$rc"
  else
    return 1
  fi
}

at_or_after() { [ "$(version_key "$1")" -ge "$(version_key "$2")" ]; }

[ "$#" -eq 1 ] || usage
TAG="$1"
[[ "$TAG" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-rc\.[0-9]+)?$ ]] || usage
[[ "$LOOKUP" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || usage
[ -z "$NOTES_SHA256" ] || [[ "$NOTES_SHA256" =~ ^[0-9a-f]{64}$ ]] || usage
VERSION="${TAG#v}"
# The wheel alone keeps the PEP 440 spelling of the version.
PEP440="${VERSION/-rc./rc}"

if ! at_or_after "$VERSION" "$FIRST_VERIFIABLE"; then
  echo "ERROR: $TAG predates signed, attested releases; the first verifiable release is v$FIRST_VERIFIABLE" >&2
  exit 1
fi

for tool in gh cosign uv curl sha256sum; do
  command -v "$tool" > /dev/null || fail "tools" "'$tool' is not on PATH"
done
gh attestation verify --help > /dev/null 2>&1 \
  || fail "tools" "this gh ($(gh --version | head -n1)) has no 'attestation' command; install gh 2.49 or later"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
FILES="$WORK/files"
mkdir -p "$FILES"

# JSON is read by a Python that uv supplies, so the script needs no jq.
py() { uv run --no-project --quiet python -I -c "$1" "${@:2}"; }

IMAGE_FILE="blizzard-hub-$VERSION-image.txt"

# --- 0. the tagged tree -------------------------------------------------------------------

echo "== 0. tagged tree"
COMMIT_JSON="$(gh api "repos/$LOOKUP/commits/$TAG")" \
  || fail "tagged tree" "$TAG cannot be resolved to a commit on $LOOKUP"
read -r SOURCE ROOT_TREE < <(py '
import json, re, sys
c = json.loads(sys.argv[1])
sha, tree = c.get("sha"), c.get("commit", {}).get("tree", {}).get("sha")
ok = all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{40}", v) for v in (sha, tree))
print(sha, tree) if ok else sys.exit(1)
' "$COMMIT_JSON") || fail "tagged tree" "the commit $LOOKUP returned for $TAG names no commit and root tree"

TREE_JSON="$(gh api "repos/$LOOKUP/git/trees/$ROOT_TREE")" \
  || fail "tagged tree" "the root tree $ROOT_TREE of $TAG cannot be read from $LOOKUP"
# Prints `absent`, or the marker's blob SHA; any other shape of the root or the entry exits 1.
ENTRY="$(py '
import json, re, sys
t = json.loads(sys.argv[1])
if t.get("truncated") is not False or not isinstance(t.get("tree"), list):
    sys.exit("the root tree is truncated or incomplete")
hits = [e for e in t["tree"] if isinstance(e, dict) and e.get("path") == sys.argv[2]]
if not hits:
    print("absent")
elif len(hits) == 1 and hits[0].get("type") == "blob" and hits[0].get("mode") == "100644" \
        and re.fullmatch(r"[0-9a-f]{40}", str(hits[0].get("sha"))):
    print(hits[0]["sha"])
else:
    sys.exit(f"{sys.argv[2]} is not one tracked regular file: {hits}")
' "$TREE_JSON" "$MARKER" 2>&1)" || fail "tagged tree" "$TAG's root tree: $ENTRY"

# Absent pins or schema 1 mean the original publisher and the original distribution name; schema 2 names
# its publisher and ships the distribution as winter-fleet. A schema or publisher this script does not
# know fails rather than guessing who signed.
PUBLISHER="paul-gross/blizzard"
DIST="blizzard"
MARKED=false
if [ "$ENTRY" != "absent" ]; then
  BLOB_JSON="$(gh api "repos/$LOOKUP/git/blobs/$ENTRY")" \
    || fail "tagged tree" "the $MARKER blob $ENTRY cannot be read from $LOOKUP"
  SCHEMA="$(py '
import base64, json, sys, tomllib
b = json.loads(sys.argv[1])
if b.get("encoding") != "base64" or not isinstance(b.get("content"), str):
    sys.exit("not a base64 blob")
doc = tomllib.loads(base64.b64decode(b["content"], validate=False).decode("utf-8"))
s = doc.get("schema")
if type(s) is not int:
    sys.exit("no integer schema")
print(s, doc.get("publisher", "-") if s == 2 else "-")
' "$BLOB_JSON" 2>&1)" || fail "tagged tree" "$MARKER at $TAG cannot be read: $SCHEMA"
  case "$SCHEMA" in
    "1 -") ;;
    "2 paul-gross/blizzard" | "2 c5xlabs/winter-fleet") DIST="winter-fleet" PUBLISHER="${SCHEMA#2 }" ;;
    2\ *) fail "tagged tree" "$MARKER at $TAG names publisher ${SCHEMA#2 }, which this verifier does not know" ;;
    *) fail "tagged tree" "$MARKER at $TAG declares schema ${SCHEMA%% *}, which this verifier does not know" ;;
  esac
  MARKED=true
fi
echo "   $TAG is $SOURCE; publisher $PUBLISHER; clients $([ "$MARKED" = true ] && echo required || echo absent)"

# Client files are held to their exact source, which needs gh 2.68's --source-digest and --source-ref.
if [ "$MARKED" = true ]; then
  ATTEST_HELP="$(gh attestation verify --help 2>&1)"
  [[ "$ATTEST_HELP" == *--source-digest* && "$ATTEST_HELP" == *--source-ref* ]] \
    || fail "tools" "this gh ($(gh --version | head -n1)) cannot check a client file's exact source; install gh 2.68 or later"
fi

# A wheel's file name spells the distribution with underscores, and its console script is the distribution's name.
WHEEL="${DIST//-/_}-$PEP440-py3-none-any.whl"
REQ="$DIST-$VERSION-requirements.txt"
REQ_PG="$DIST-$VERSION-requirements-pg.txt"

IMAGE_REPO="$PUBLISHER-hub"
# Attestations stay with the account that made them when a repository moves, so they are looked up by owner; the
# certificate identity below still names the one repository and workflow.
OWNER="${PUBLISHER%%/*}"
IDENTITY_REGEX="^https://github\\.com/${PUBLISHER//./\\.}/\\.github/workflows/release\\.yml@refs/tags/v"
EXACT_IDENTITY="https://github.com/$PUBLISHER/.github/workflows/release.yml@refs/tags/$TAG"
RELEASE_URL="https://github.com/$PUBLISHER/releases/download/$TAG"

cosign_verify() {
  cosign verify --certificate-oidc-issuer "$OIDC_ISSUER" --certificate-identity-regexp "$IDENTITY_REGEX" "$@"
}

attest_verify() {
  gh attestation verify "$1" --owner "$OWNER" --cert-oidc-issuer "$OIDC_ISSUER" \
    --cert-identity-regex "$IDENTITY_REGEX" "${@:2}"
}

registry_token() {
  curl -fsSL "https://ghcr.io/token?scope=repository:$IMAGE_REPO:pull" \
    | py 'import json, sys; print(json.load(sys.stdin)["token"])'
}

# The client files alone are held to this exact tag, workflow and commit.
attest_exact() {
  gh attestation verify "$1" --owner "$OWNER" --cert-oidc-issuer "$OIDC_ISSUER" \
    --cert-identity "$EXACT_IDENTITY" --source-digest "$SOURCE" --source-ref "refs/tags/$TAG"
}

# --- 1. the image -------------------------------------------------------------------------

echo "== 1. image"
gh release download "$TAG" --repo "$LOOKUP" --dir "$FILES" --pattern "$IMAGE_FILE" \
  || fail "image" "$IMAGE_FILE is not on the release page"
IMAGE_REF="$(head -n1 "$FILES/$IMAGE_FILE")"
[[ "$IMAGE_REF" =~ ^ghcr\.io/$IMAGE_REPO@(sha256:[0-9a-f]{64})$ ]] \
  || fail "image" "$IMAGE_FILE does not hold ghcr.io/$IMAGE_REPO@sha256:<digest>: '$IMAGE_REF'"
DIGEST="${BASH_REMATCH[1]}"

cosign_verify "$IMAGE_REF" > /dev/null \
  || fail "image" "the signature on $IMAGE_REF does not verify under the release identity"

TOKEN="$(registry_token)" || fail "image" "no anonymous registry token for $IMAGE_REPO"
ACCEPT="application/vnd.oci.image.index.v1+json,application/vnd.docker.distribution.manifest.list.v2+json"
TAG_DIGEST="$(curl -fsSL -I -H "Authorization: Bearer $TOKEN" -H "Accept: $ACCEPT" \
  "https://ghcr.io/v2/$IMAGE_REPO/manifests/$VERSION" \
  | tr -d '\r' | awk 'tolower($1) == "docker-content-digest:" { print $2 }')" \
  || fail "image" "the registry has no tag $VERSION on $IMAGE_REPO"
[ "$TAG_DIGEST" = "$DIGEST" ] \
  || fail "image" "tag $VERSION on $IMAGE_REPO resolves to '$TAG_DIGEST', not the release's $DIGEST"

# --- 2. the image's attestations ----------------------------------------------------------

echo "== 2. image attestations"
curl -fsSL -H "Authorization: Bearer $TOKEN" -H "Accept: $ACCEPT" \
  "https://ghcr.io/v2/$IMAGE_REPO/manifests/$DIGEST" > "$WORK/index.json" \
  || fail "image attestations" "the manifest list $DIGEST cannot be read from the registry"
[ "sha256:$(sha256sum "$WORK/index.json" | cut -d' ' -f1)" = "$DIGEST" ] \
  || fail "image attestations" "the manifest list read from the registry does not hash to $DIGEST"

attest_verify "oci://$IMAGE_REF" > /dev/null \
  || fail "image attestations" "the build provenance of $IMAGE_REF does not verify"

# The bills of materials are attested against each platform's digest, not the list's.
for ARCH in amd64 arm64; do
  PLATFORM_DIGEST="$(py '
import json, sys
arch = sys.argv[1]
for m in json.load(open(sys.argv[2]))["manifests"]:
    p = m.get("platform", {})
    if p.get("os") == "linux" and p.get("architecture") == arch:
        print(m["digest"])
        break
' "$ARCH" "$WORK/index.json")" || true
  [[ "$PLATFORM_DIGEST" =~ ^sha256:[0-9a-f]{64}$ ]] \
    || fail "image attestations" "the manifest list holds no linux/$ARCH image"
  attest_verify "oci://ghcr.io/$IMAGE_REPO@$PLATFORM_DIGEST" --predicate-type "$SPDX_PREDICATE" > /dev/null \
    || fail "image attestations" "the linux/$ARCH bill of materials does not verify"
done

# --- 3. the attached files ----------------------------------------------------------------

echo "== 3. attached files"
EXPECTED=("$WHEEL" "$REQ" "$REQ_PG" "$DIST-$VERSION.spdx.json" "$IMAGE_FILE" "SHA256SUMS"
  "blizzard-hub-$VERSION-linux-amd64.spdx.json" "blizzard-hub-$VERSION-linux-arm64.spdx.json")
CLIENTS=()
if [ "$MARKED" = true ]; then
  for TARGET in "${TARGETS[@]}"; do
    for ROLE in "${ROLES[@]}"; do
      CLIENTS+=("$ROLE-$TARGET.tar.xz")
    done
  done
fi
for ARCHIVE in "${CLIENTS[@]}"; do EXPECTED+=("$ARCHIVE" "$ARCHIVE.sha256"); done
STATUS="$(gh api "repos/$LOOKUP/compare/$COMPAT_BREAKS_COMMIT...$TAG" --jq .status)" \
  || fail "attached files" "cannot compare $TAG against $COMPAT_BREAKS_COMMIT"
case "$STATUS" in ahead | identical) EXPECTED+=("compat-breaks.json") ;; esac

PAGE="$(gh release view "$TAG" --repo "$LOOKUP" --json assets --jq '.assets[].name' | LC_ALL=C sort)" \
  || fail "attached files" "the release page for $TAG cannot be read"
WANT="$(printf '%s\n' "${EXPECTED[@]}" | LC_ALL=C sort)"
MISSING="$(LC_ALL=C comm -13 <(echo "$PAGE") <(echo "$WANT"))"
EXTRA="$(LC_ALL=C comm -23 <(echo "$PAGE") <(echo "$WANT"))"
[ -z "$MISSING" ] || fail "attached files" "the release page is missing: $(echo $MISSING)"
[ -z "$EXTRA" ] || fail "attached files" "the release page holds files outside the inventory: $(echo $EXTRA)"

gh release download "$TAG" --repo "$LOOKUP" --dir "$FILES" --clobber \
  || fail "attached files" "the files cannot be downloaded from $TAG"
COVERAGE="$(py '
import re, sys
want = sorted(n for n in sys.argv[2:] if n != "SHA256SUMS")
names = []
for line in open(sys.argv[1], encoding="utf-8").read().splitlines():
    m = re.fullmatch(r"[0-9a-f]{64}  (\S+)", line)
    if not m:
        sys.exit(f"malformed line {line!r}")
    names.append(m.group(1))
if sorted(names) != want:
    dup = sorted({n for n in names if names.count(n) > 1})
    sys.exit(f"missing {sorted(set(want) - set(names))}, extra {sorted(set(names) - set(want))}, repeated {dup}")
' "$FILES/SHA256SUMS" "${EXPECTED[@]}" 2>&1)" \
  || fail "attached files" "SHA256SUMS does not list every other file exactly once: $COVERAGE"
(cd "$FILES" && sha256sum -c SHA256SUMS > /dev/null) \
  || fail "attached files" "sha256sum -c SHA256SUMS fails over the downloaded files"

for ARCHIVE in "${CLIENTS[@]}"; do
  [ "$(cat "$FILES/$ARCHIVE.sha256"; echo x)" = "$(sha256sum "$FILES/$ARCHIVE" | cut -d' ' -f1)  $ARCHIVE
x" ] || fail "attached files" "$ARCHIVE.sha256 is not exactly the archive's SHA-256, two spaces, its name and a newline"
done

for NAME in "${EXPECTED[@]}"; do
  attest_verify "$FILES/$NAME" > /dev/null \
    || fail "attached files" "the build provenance of $NAME does not verify"
done
attest_verify "$FILES/$WHEEL" --predicate-type "$SPDX_PREDICATE" > /dev/null \
  || fail "attached files" "the wheel's bill of materials does not verify"
for ARCHIVE in "${CLIENTS[@]}"; do
  for NAME in "$ARCHIVE" "$ARCHIVE.sha256"; do
    attest_exact "$FILES/$NAME" > /dev/null \
      || fail "attached files" "$NAME carries no provenance from $EXACT_IDENTITY at $SOURCE"
  done
done

WHEEL_SUM="$(awk -v f="$WHEEL" '$2 == f { print $1 }' "$FILES/SHA256SUMS")"
PROJECT_LINE="$DIST @ $RELEASE_URL/$WHEEL --hash=sha256:$WHEEL_SUM"
for NAME in "$REQ" "$REQ_PG"; do
  [ "$(tail -n1 "$FILES/$NAME")" = "$PROJECT_LINE" ] \
    || fail "attached files" "$NAME does not end with the project line naming this release's wheel at its SHA256SUMS hash"
done

# --- 4. the install -----------------------------------------------------------------------

echo "== 4. install"
uv venv --quiet --python 3.12 "$WORK/venv" || fail "install" "a fresh Python 3.12 virtualenv cannot be created"
uv pip sync --quiet --python "$WORK/venv" --require-hashes "$RELEASE_URL/$REQ" \
  || fail "install" "uv pip sync --require-hashes from the release's $REQ fails"
REPORTED="$("$WORK/venv/bin/$DIST" --version)" || fail "install" "$DIST --version fails in the fresh virtualenv"
[ "$REPORTED" = "$DIST, version $PEP440" ] \
  || fail "install" "$DIST --version printed '$REPORTED', expected '$DIST, version $PEP440'"

# --- 5. the notes -------------------------------------------------------------------------

if [ -n "$NOTES_SHA256" ]; then
  echo "== 5. notes"
  # The body goes through stdin: a release body can outgrow a single command-line argument.
  NOTES_DIGEST="$(gh api "repos/$LOOKUP/releases/tags/$TAG" | py '
import hashlib, json, sys
body = json.load(sys.stdin).get("body")
print(hashlib.sha256(body.encode("utf-8")).hexdigest()) if isinstance(body, str) and body else sys.exit(1)
')" || fail "notes" "the release page for $TAG cannot be read or carries no notes"
  [ "$NOTES_DIGEST" = "$NOTES_SHA256" ] \
    || fail "notes" "the published notes hash to $NOTES_DIGEST, not the candidate's verified $NOTES_SHA256"
  echo "OK: $TAG verified (tagged tree, image, image attestations, attached files, install, notes)"
else
  echo "OK: $TAG verified (tagged tree, image, image attestations, attached files, install)"
fi
