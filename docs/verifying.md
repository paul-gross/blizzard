# Verifying a release

This document owns how a stranger checks that a release is what blizzard built, without trusting blizzard: what a
release publishes, the identity that signs it, and the check for each artifact. The first release it applies to is
`v0.2.0-rc.2`; an earlier tag carries none of this.

## What a release publishes

A release `vX.Y.Z` (or `vX.Y.Z-rc.N`) is a GitHub release on `c5xlabs/winter-fleet` plus an image on GHCR. Its page
carries exactly these files; `<v>` is the version without its `v`, and the wheel alone spells it the PEP 440 way
(`0.2.0rc2`):

| File                                     | What it is                                                             |
| ---------------------------------------- | ---------------------------------------------------------------------- |
| `winter_fleet-<pep440>-py3-none-any.whl` | the wheel                                                              |
| `winter-fleet-<v>-requirements.txt`      | every dependency pinned with hashes, ending in a line naming the wheel |
| `winter-fleet-<v>-requirements-pg.txt`   | the same for a Postgres-backed hub                                     |
| `winter-fleet-<v>.spdx.json`             | the wheel's bill of materials                                          |
| `blizzard-hub-<v>-image.txt`             | one line: `ghcr.io/c5xlabs/winter-fleet-hub@sha256:<digest>`           |
| `blizzard-hub-<v>-linux-amd64.spdx.json` | the image's bill of materials, `linux/amd64`                           |
| `blizzard-hub-<v>-linux-arm64.spdx.json` | the image's bill of materials, `linux/arm64`                           |
| `compat-breaks.json`                     | the compatibility report (not `v0.2.0` or `release/0.2`)               |
| `SHA256SUMS`                             | the checksum of every other file                                       |

A release whose tagged tree carries a root `fleet-cli-release.toml` of a known schema also carries the Fleet clients:
sixteen more files, one archive and its sidecar per role and target. `<target>` is each of `x86_64-unknown-linux-musl`,
`aarch64-unknown-linux-musl`, `x86_64-apple-darwin` and `aarch64-apple-darwin`:

| File                                   | What it is                                               |
| -------------------------------------- | -------------------------------------------------------- |
| `winter-hub-<target>.tar.xz`           | the Hub client for one target                            |
| `winter-hub-<target>.tar.xz.sha256`    | one line: the archive's SHA-256, two spaces and its name |
| `winter-runner-<target>.tar.xz`        | the Runner client for one target                         |
| `winter-runner-<target>.tar.xz.sha256` | the same for the Runner archive                          |

`SHA256SUMS` then covers them too. A tree without the marker carries none of them; a missing client file on a marked
tree, or a client file on an unmarked one, is a failed verification, never a sign of an older shape.

The hub image is the multi-arch manifest list at the digest in `blizzard-hub-<v>-image.txt`; its tag `<v>` resolves to
the same digest. There is no package-index release.

## The release identity

Everything is signed or attested keylessly by the release workflow, so one identity covers every check:

- **Issuer:** `https://token.actions.githubusercontent.com`
- **Identity:** `https://github.com/c5xlabs/winter-fleet/.github/workflows/release.yml@refs/tags/v<version>`, matched as
  the regexp `^https://github\.com/c5xlabs/winter-fleet/\.github/workflows/release\.yml@refs/tags/v`

`c5xlabs/winter-fleet` has cut every release after 0.7.0, and its image is `ghcr.io/c5xlabs/winter-fleet-hub`.
`paul-gross/blizzard` is where the repository lived through 0.7.0, and every release cut there keeps that identity and
its `ghcr.io/paul-gross/blizzard-hub` image: check one the same way with `paul-gross/blizzard` in place of
`c5xlabs/winter-fleet`, `paul-gross` as the `--owner`, and that image.

An artifact from any other workflow, the `edge` channel's included, cannot satisfy a check against it.

## Checking each artifact

Needs `gh` 2.49 or later (for `gh attestation`), `cosign`, and `sha256sum`. A release that carries the Fleet clients
needs `gh` 2.68 or later, the first with `--source-digest` and `--source-ref`.

**The image's signature.** Take the digest from the image file, then:

```bash
cosign verify ghcr.io/c5xlabs/winter-fleet-hub@sha256:<digest> \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity-regexp '^https://github\.com/c5xlabs/winter-fleet/\.github/workflows/release\.yml@refs/tags/v'
```

The `gh` commands below look attestations up by `--owner`, because GitHub keeps them with the account that published
them even after the repository moves. The signer named beside it is what ties a file to this repository.

**The image's provenance and bills of materials.** Provenance attaches to the manifest list; each platform's bill of
materials attaches to that platform's own digest, found in the manifest list:

```bash
gh attestation verify oci://ghcr.io/c5xlabs/winter-fleet-hub@sha256:<digest> --owner c5xlabs \
  --cert-oidc-issuer https://token.actions.githubusercontent.com \
  --cert-identity-regex '^https://github\.com/c5xlabs/winter-fleet/\.github/workflows/release\.yml@refs/tags/v'
gh attestation verify oci://ghcr.io/c5xlabs/winter-fleet-hub@sha256:<platform-digest> --owner c5xlabs --signer-repo c5xlabs/winter-fleet \
  --predicate-type https://spdx.dev/Document/v2.3
```

**Any attached file's provenance.** Every file on the release page carries build provenance:

```bash
gh attestation verify winter-fleet-<v>-requirements.txt --owner c5xlabs --signer-repo c5xlabs/winter-fleet
```

**A Fleet client's provenance.** A client archive or sidecar is held to its exact tag and commit, not the tag regexp, so
a valid signature from another tag cannot vouch for it. `<sha>` is the commit the tag peels to:

```bash
gh attestation verify winter-hub-<target>.tar.xz --owner c5xlabs \
  --cert-oidc-issuer https://token.actions.githubusercontent.com \
  --cert-identity https://github.com/c5xlabs/winter-fleet/.github/workflows/release.yml@refs/tags/v<version> \
  --source-digest <sha> --source-ref refs/tags/v<version>
```

Then check each sidecar against its archive: `sha256sum -c winter-hub-<target>.tar.xz.sha256`.

**The wheel's bill of materials.** The same command with the wheel and
`--predicate-type
https://spdx.dev/Document/v2.3`; the `.spdx.json` file is that document.

**The checksums.** Download every file into one directory, then `sha256sum -c SHA256SUMS` from inside it. A requirements
file's last line names the wheel at its `SHA256SUMS` hash, so verifying the requirements file's provenance vouches for
the wheel and every dependency an install fetches.

## Running all of it

[`scripts/verify-release.sh`](../scripts/verify-release.sh) `<tag>` runs every check above, plus a fresh install from
the release's requirements file, against a published release with no checkout; it needs `gh`, `cosign`, `uv`, and
`curl`, and refuses a tag before `v0.2.0-rc.2`. It reads the tag's commit and complete root tree first: a tracked
`fleet-cli-release.toml` of a known schema means the release also carries all eight Fleet client archives, each with a
`.sha256` sidecar, attested by `release.yml` at that exact tag and commit; a tree without it is held to the original
file set. It reads the tag and release page from `RELEASE_LOOKUP_REPO` (default `c5xlabs/winter-fleet`) but checks every
signature, image name and requirements URL against the publisher the tagged tree names. With `RELEASE_NOTES_SHA256` set,
it also requires the release body's UTF-8 bytes to hash to that digest, which is how a marked promotion's run holds its
published notes to its candidate's. The release workflow runs it as its `verify` job, before the client installs
([ci.md](./ci.md#releasing-the-native-clients)).
