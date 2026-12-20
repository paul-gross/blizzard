# Secrets

The hub stores named credentials, written once and never read back. A value is encrypted at rest under a hub key held
outside the store, and no API response, CLI output, log line, trace attribute, or event-log row carries it.

## The verbs

`winter hub secret create <name>`, `set <name>`, `list [--include-retired]`, `get <name>`, `retire <name>` and
`enable <name>` are the verbs; `winter-fleet hub secret rotate-key`, below, runs on the hub's own machine. A name is
lowercase letters, digits, and hyphens.

`create` and `set` read the value from stdin and takes no value argument or option, so the value never lands in shell
history or the process list:

```bash
printf '%s' "$TOKEN" | winter hub secret create gh-token
```

Trailing CR/LF is stripped and an empty value is refused. `create` stores a new secret at revision 1 and refuses a name
that already exists. `set` replaces an existing secret at the next revision and refuses an unknown name. `get` and
`list` report the name, revision, who replaced the value and when, and whether the secret is retired.

`retire` is a reversible brake: a retired secret is hidden from `list` unless `--include-retired` is given, and cannot
be replaced until `enable` lifts it. Retirement never deletes the stored value.

A work source names the secret it reads with, and a [repository](./repositories.md) names the one it lands with. `get`
and `list` report the active records that do, as `used by` in `get` and `references` in `--json`. `retire` is refused
while any active record still uses the secret, and the refusal names them; retire or repoint those records first. A
record that is itself retired no longer counts.

Every create, replace, retire, and enable is also recorded in the [change log](./config-changes.md), without the value.

Writes need the `config:edit` permission, held by a tenant's `admin`; reads need `fleet:view`. A secret belongs to the
tenant the call acts in ([tenants.md](./tenants.md#naming-the-tenant-a-call-acts-in)).

The board's Setup page ([who sees Setup](./board.md#who-sees-setup-and-settings)) lists secrets with the records that
use each one. On a desktop, a user with `config:edit` can create a secret, replace its value, retire it, and enable it
there; Retire is unavailable while a record uses the secret. The value is typed or pasted into a field that keeps its
line breaks, as a private key's need, and hides what it holds — Chromium-based browsers and Safari draw each character
as a dot, and others, such as Firefox, blur it — and is sent as entered; it is never shown again, and no page of the
board displays it. On a phone the page is read-only and names the `winter hub secret set` command.

Over HTTP, `POST /api/secrets` creates and `PUT /api/secrets/{name}/value` replaces. A replace carrying an `If-Match`
header answers 409, naming the current revision, when that revision has moved.

## The hub key

A secret is sealed with AES-256-GCM under a 32-byte hub key, bound to its name and revision, so a ciphertext copied to
another row or restored at an older revision fails to open. The key has two sources; the first that applies wins:

1. **`BZ_HUB_SECRET_KEY`**, 32 random bytes in base64, is the only generation when set. `BZ_HUB_SECRET_KEY_PREVIOUS`
   optionally names the generation it replaced, so rows sealed under it stay readable until rotated. A malformed value
   fails the hub start naming the variable, never its content. Both are read once at start.
2. **`data/auth/secret-keys/`** in the hub's runtime directory otherwise. `winter-fleet hub init` and the first hub
   start mint it. The directory is `0700`, each key file `0600`, and `meta.json` names the `current` and `previous`
   generations.

The hub refuses to start when any stored secret, retired ones included, is sealed under a generation its key source does
not hold, and names the missing generation.

## Rotating the key

`winter-fleet hub secret rotate-key [--dir <hub runtime dir>]` runs offline, on the hub host, against the store and key
source directly. The key is the hub's, so it re-seals every open tenant's rows under the new current key, one
transaction per tenant, leaving each secret's revision unchanged. A concurrent replace between a tenant's read and
commit rolls that tenant's re-seal back and exits non-zero, leaving the old key current; run it again.

- **Directory source.** The verb mints a new generation, re-seals every tenant's rows into it, then — only once every
  tenant succeeded — promotes it to `current` and demotes the old current to `previous`. A running hub reads the key
  files from disk on use, so it keeps decrypting throughout and needs no restart. The verb deletes a generation file
  only once no row references it.
- **Environment source.** Set `BZ_HUB_SECRET_KEY` to the new key and `BZ_HUB_SECRET_KEY_PREVIOUS` to the old one, run
  the verb, then restart the hub with the new key. With the previous key absent while rows need it, the verb refuses and
  names the missing generation.

## Key loss

The values are unrecoverable without their key. If every generation a row was sealed under is lost, the hub will not
start; restore the key from backup, or remove the secrets from the store and `set` each one again.
[Back up](../backup.md) `data/auth/secret-keys/` together with the store.
