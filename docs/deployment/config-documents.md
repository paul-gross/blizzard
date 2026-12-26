# Configuration documents

A configuration document declares forges, credentials, work sources, repositories, projects, urgencies, the tenant's
settings, scopes, routines, and cadences in one YAML, JSON, or TOML file. `winter hub config apply` reconciles the hub's
stored records to it in a single transaction, and `winter hub config export` writes the current records back out as a
document.

```bash
winter hub config apply config.yaml --dry-run
winter hub config apply config.yaml
winter hub config export --format json > config.json
```

This is a **tenant** document: its `settings` section sets the tenant default urgency, not hub-wide operational
settings. For those, use the separate [hub settings document](./hub-settings.md#documents-and-history).

## The document

```yaml
version: 3
forges:
  - slug: github
    kind: github
    api_base: https://api.github.com
secrets: [gh-token]
credentials:
  - slug: deploy
    name: Deploy token
    forge: github
    binding: github.token
    secret: gh-token
    settings: { variant: classic }
work_sources:
  - slug: blizzard
    name: Blizzard
    provider: github
    locator: c5xlabs/winter-fleet
    forge: github
    credential: deploy
    annotate: true
repositories:
  - slug: blizzard
    name: Blizzard
    forge: github
    owner: c5xlabs
    repo: winter-fleet
    base_branch: master
    credential: deploy
    landing_policy: merge-on-checks
    history: linear
projects:
  - slug: blizzard
    name: Blizzard
    sources: [blizzard]
    repositories: [blizzard]
    landing_order: [blizzard]
    repository_branches: { blizzard: rust-rewrite }
urgencies:
  - slug: urgent
    name: Urgent
    color: red
    emoji: "🔥"
  - slug: standard
urgency_order: [urgent, standard]
settings:
  default_urgency: standard
scopes:
  - slug: blizzard
    project: blizzard
    description: The blizzard repository
routines:
  - slug: architecture-drift
    name: Architecture drift
    graph_name: garden-routine
    default_scope_slug: blizzard
    default_model: [claude-opus]
    default_urgency: standard
    project: blizzard
    scopes: [blizzard]
cadences:
  - slug: evening
    project: blizzard
    schedule:
      cron: "0 20 * * *"
      zone: America/Chicago
    spacing: 10d
    chores:
      - key: arch
        routine: architecture-drift
        scopes: all
        urgency: urgent
```

`version` is `3`: a document with any other `version`, or none, is refused `422 config_version_retired` at `version`,
naming version 3. Version 1, whose entries carried the forge's address in place of `forge`, is retired
([upgrade.md](../upgrade.md#forges-replace-the-address-fields)), and so is version 2, whose entries named a secret in
place of `credential` ([upgrade.md](../upgrade.md#repositories-and-work-sources-name-only-a-credential)). Each entry
carries the fields its own record takes, so [work sources](./work-sources.md), [repositories](./repositories.md),
[scopes and routines](./routines-and-scopes.md), and [cadences](./cadences.md) own the field meanings, and
`GET /api/config/schema/work-sources`, `/repositories`, `/scopes`, `/routines`, and `/cadences` serve each entry's JSON
Schema, `/api/config/schema/forges` serves forge entries, and `/api/config/schema/credentials` credential entries — each
at `?version=3`, the default; any other version is refused `config_version_retired`. An unknown field is refused.
`secrets` lists secret names that must already exist and be active; a document never carries a secret's value, so set
one first with `winter hub secret create`. [Credentials](#credentials) are declared under `credentials`, and
[credentials.md](./credentials.md) owns the credential record.

A scope entry is keyed by its `slug`, and so is a routine entry, which must state it; a routine's `name` is its editable
display name. An entry that states a `name` sets the display name, and one that leaves it out never touches the stored
display name, so re-applying it after an operator renamed the routine leaves that name alone. A routine's `scopes`
states its linked scope set, its default scope always among it; an entry that leaves `scopes` out keeps the stored set.
Every scope a routine entry names, as its `default_scope_slug` or in `scopes`, must be stored already or declared in the
same document's `scopes` section, and its `graph_name` must name an enabled graph when the entry creates the routine or
moves it to another graph; otherwise the entry is refused. An apply never creates a scope the document does not declare.

A routine's `default_urgency` and a chore's `urgency` name an urgency by slug, and each must name one stored already or
declared in the same document's `urgencies` section; one naming neither is refused `422 urgency_unknown`, and one naming
a retired urgency `422 urgency_retired`. These are the only references a cadence entry is refused for. Export writes
both as slugs.

A work source entry and a repository entry are each keyed by its `slug`; its `name` is the display name, the slug when a
new record's entry leaves it out and as stored when an existing record's does. An entry without a `slug` is refused
`422` naming the field: the key that was a work source's or a repository's `name` is its `slug` now. A slug a record of
the same kind has left is refused `422`, naming that record: name it by its current slug
([work-sources.md](./work-sources.md#naming-a-work-source), [repositories.md](./repositories.md#naming-a-repository)). A
work source entry whose slug is `hub`, the built-in source's, is refused `422` at its `slug`; it may carry
`held_for_seconds` and `timeout_seconds` ([work-sources.md](./work-sources.md#held_for_seconds)), `null` clearing
either. A repository entry may carry `landing_policy`, `allow_no_ci`, `park_timeout_hours`, and `no_ci_grace_seconds`
([repositories.md](./repositories.md#fields)), `null` clearing either of the last two; an unknown policy, or one the
repository's forge cannot honour, is refused `422` at the entry's `landing_policy`. `allow_no_ci` defaults to false on
creation; explicitly set it to true only for a repository intentionally without CI. An omitted field on an existing
record leaves its setting alone. See [delivery policy](./delivery-policy.md#checks-and-missing-ci) for the grace period
and recovery of an in-flight visit. An entry may also set `history` to `any`, `linear`, or `single-commit`; omitted on
creation it defaults to `any`. [Required history](./delivery-policy.md#required-history) explains what each requires and
when it applies.

A work source or repository entry names its forge with `forge`, an id or a slug; the forge carries the API and web
origins, so an entry carrying `forge_api_url`, `api_base`, or `web_base` is refused as an unknown field.

A forge entry is keyed by `slug` and carries `kind`, `api_base`, and optional `name`, `web_base`,
`rate_reserve_watching_pct` and `rate_reserve_sweeping_pct`
([what they hold back](./forges.md#rate_reserve_watching_pct)), `attempt_timeout_seconds`, and `retry_delays_seconds`;
an explicit `null` returns either call-timing field to its default, and a full export writes both, `null` when unset.
The kind of an existing forge cannot change. A slug another forge left is refused, naming its holder. Forge entries
reconcile after the secret check and before sources and repositories, so those entries may name a forge declared in the
same file. [forges.md](./forges.md) owns the forge record.

A project entry is keyed by its `slug`; one the document creates needs a `name`. A `color` it states is stored, and one
it leaves out keeps the stored color, or gives a created project the tenant's least-used one
([projects.md](./projects.md#a-projects-color)). A `sources` or `repositories` list the entry states is the project's
whole set of links of that kind, so a name it leaves out is unlinked; a list it leaves out keeps the stored links
([projects.md](./projects.md#links)). A project names a work source or a repository by its id, its slug, or a slug the
record left, among the records of that kind the apply leaves — those stored and those the document declares. A slug a
project has left is refused `422`, naming that project: name it by its current slug. A `landing_order` lists the
repositories the project ranks, first to land first, and leaves every other linked repository unranked
([projects.md](./projects.md#landing-order)); it applies after the entry's links, so one entry may link a repository and
rank it, and an entry that leaves it out keeps the stored order. A `repository_branches` map, from a linked repository —
by id or slug — to a branch name, is the project's whole set of link base branches
([projects.md](./projects.md#a-links-base-branch)): each repository it names gets that branch, and every other
repository the project links inherits its repository's `base_branch`. It applies after the entry's links, so one entry
may link a repository and name its branch; naming a repository the project does not link, or a name that is no git
branch name, is refused `422` on `repository_branches`, and an entry that leaves the map out keeps the stored branches.
A scope or routine entry names its project with `project`, an id or a slug; an entry without one belongs to the tenant's
only project, and is refused `project_required` when the tenant holds several.

An urgency entry is keyed by its `slug` and carries the fields [urgencies.md](./urgencies.md#the-fields) owns, an `icon`
as its `media_type` and its bytes in base64 `data`. One the tenant does not hold is created at the least urgent end, in
document order; one it holds is edited in the fields the entry states, and `null` on `emoji` or `icon` clears the mark,
whose rules [marks.md](./marks.md#the-rules) owns. An entry naming a retired urgency is refused `422 urgency_retired`
rather than enabled: enabling an urgency is `winter hub urgency enable`. A stated `urgency_order` is the whole live
order, most urgent first, naming every urgency live once the apply has run exactly once, else it is refused
`422 urgency_order_incomplete`; left out, the order stands. A stated `settings.default_urgency` sets the tenant's
default. An order or default naming an urgency neither stored nor declared is refused `422 urgency_unknown`, and one
naming a retired urgency `422 urgency_retired`. An apply never retires an urgency. The three sections apply in that
order, after the projects and before the scopes and the routines.

A cadence entry is keyed by its `slug` within its project, and names its project with `project` as a scope entry does. A
`chores` list it states is the cadence's whole list, matched to the stored chores by `key`; one it leaves out keeps the
stored chores. A chore's routine and scopes are named by slug and need not resolve, unlike its `urgency`: an entry
naming a routine nobody declared is applied, and the cadence's view shows it as attention
([cadences.md](./cadences.md#attention)). A cadence entry is compared by its effective value, so a spacing stated as
`240m` matches a stored `4h`, and an entry leaving `anchor`, `promote`, or `name` out matches their defaults.

The CLI picks the format by extension: `.yaml` and `.yml` read as YAML, `.json` as JSON, and `.toml` as TOML. It sends
the original file bytes using the selected format's media type. Over HTTP, `POST /api/config/apply` selects the format
by `Content-Type`: `application/yaml`, `application/json`, or `application/toml`; an unsupported type is refused with
415. Graph mint also accepts TOML input by extension.

## Credentials

Each work source and repository entry names the credential it acts with as `credential`, an id or a slug. A credential
entry is keyed by its `slug` and carries `forge`, an id or a slug, `binding`, `secret`, `settings`, and an optional
`name`. A stored credential's `forge` and `binding` never change: an entry stating another is refused
`422 credential_binding_immutable` at that field. An entry acting as an authority another credential on its forge holds
is refused `422 credential_authority_taken` at its `secret`, and a slug another credential left `422 value_error` at its
`slug`, naming that credential. A secret move changes only the credential, and every record acting with it reads the new
secret. An apply never retires a credential the document leaves out.

Credential entries reconcile after the forges and the secret check and before the work sources and repositories, so a
referrer may name a credential declared in the same file. A referrer acts with the credential it names, as the apply
leaves it. One naming a credential neither stored nor declared, or a retired one, is refused
`422 credential_unavailable` at its `credential`, and one naming a credential of another forge
`422 credential_forge_mismatch`. An entry that creates a record must name a credential, and one that leaves it out keeps
a stored record's. An entry carrying `secret` or `secret_name` is refused `422 field_moved_to_credential` at that field,
naming `credential`.

## What an apply does

An apply looks at each record the document names, forges and then credentials before work sources and repositories,
projects next, then urgencies, the urgency order, and the settings, then scopes before routines, and cadences after
routines:

| The record is…                        | The apply…                                           | Outcome row |
| ------------------------------------- | ---------------------------------------------------- | ----------- |
| Not stored                            | Creates it from the entry                            | `create`    |
| Stored, and differs in a stated field | Edits only the fields the entry states               | `edit`      |
| Retired                               | Enables it, then edits any stated field that differs | `enable`    |
| Stored, and already as declared       | Writes nothing                                       | `unchanged` |

A field the entry leaves out is neither compared nor changed, so a partial entry never reverts a field set elsewhere. A
record the document does not name is left alone, retired or not: an apply never retires a record. `enable` appears
before the `edit` it precedes, as two rows. An urgency is the exception: an entry naming a retired one is refused, never
enabled.

Every write commits in one transaction, so the first refusal leaves the hub exactly as it was. The refusals are the ones
the per-record verbs give, each located at its entry:

- **422** for an invalid entry, a missing or retired secret, a name listed twice, a work source slugged `hub`, or a
  document that does not decode. The error's `loc` names the entry and field, such as `body.work_sources.1.provider`.
- **422** for an urgency entry, order, or default naming a retired urgency, or an order or default naming an unknown
  one, and for a routine's `default_urgency` or a chore's `urgency` naming either.
- **409** for a taken name, a taken provider and locator or forge coordinate, or a record that changed while the apply
  ran — a project's `landing_order` included, when another landing-order write for the project lands while the apply
  runs. Running the apply again plans it on the order that write left.

## Who may apply

Anyone who holds `fleet:view` in any project, or across the tenant, may apply a document. Each change it would make then
needs the verb that change needs on its own, and an entry that already stands as declared needs none:

| Change                                                                                    | Verb            | Held in                                          |
| ----------------------------------------------------------------------------------------- | --------------- | ------------------------------------------------ |
| A forge, credential, work source, repository, urgency, the urgency order, or the settings | `config:edit`   | The tenant                                       |
| A project                                                                                 | `project:edit`  | The project, or the tenant to create it          |
| A project's links, their branches, and its landing order                                  | `link:edit`     | The project, or the tenant to link or link again |
| A scope or routine                                                                        | `routine:edit`  | The project                                      |
| A cadence                                                                                 | `cadence:edit`  | The project                                      |
| A cadence the change leaves promoting its runs                                            | `chunk:control` | The project, beside `cadence:edit`               |

One missing verb writes nothing. The apply is refused `403` with the type `apply-verbs-needed`, whose `needed` lists
every missing one with its `section`, `key`, `verb` and `area`: `tenant`, or the project's slug. A dry run is judged the
same way.

Someone with neither `fleet:view` nor `config:edit` across the tenant is refused `config:edit` for every forge,
credential, secret, setting, work source and repository the document names, whether or not it exists. When something
else in the document cannot be applied either, that refusal lists these alone. A project they do not reach, or a
repository or work source that no project they view or whose links they edit has linked, answers as one that does not
exist. An entry naming no project acts in the only one they see.

## Dry run

`--dry-run`, or `?dry_run=true` over HTTP, runs the same transaction and rolls it back. It reaches every refusal a real
apply reaches and prints the same outcome rows the real apply that follows would, and it writes no change rows.

The response lists `outcomes`, each with a `kind`, `key`, `op` and the changed fields. A real apply also returns an
`apply_id`; a dry run returns `null`.

## Export

`config export` prints every active forge, work source, repository, scope, routine, and cadence, every live urgency in
order with its icon's bytes, the `urgency_order`, and the `settings` naming the default (a routine with both its `slug`
and `name`), and every active secret name, as a document that applies back as a no-op. `--format` is `yaml` (the
default) or `json`. Retired records are left out, because applying one would enable it again. Each work source and
repository is written with its `slug` and `name`, each repository with its `landing_policy`, `allow_no_ci`, `history`,
`no_ci_grace_seconds`, and any `park_timeout_hours`, each work source with any `held_for_seconds` and `timeout_seconds`
— on both endpoints — and each project's `color`, `sources` and `repositories` as slugs. A project that ranks a
repository also gets its `landing_order`; one that ranks nothing gets none. A project with a link that names its own
base branch gets its `repository_branches`; one whose links all inherit gets none. The built-in `hub` work source is
never exported.

The CLI reads `GET /api/config/export/full`, which includes repository `history` and `no_ci_grace_seconds` and each
forge's `attempt_timeout_seconds` and `retry_delays_seconds`, and falls back to `GET /api/config/export` when an older
hub does not offer the full endpoint. The legacy endpoint omits those fields even on a new hub, preserving compatibility
with older clients. Applying that document to an existing record leaves those fields alone; creating a record from it
gives their defaults, so it is not a lossless backup of them. Use the full endpoint or a current CLI against a current
hub to preserve the settings.

An export is a version-3 document, from the CLI and from both HTTP endpoints; any other `--version`, or `?version=`, is
refused `config_version_retired`. `forges` follows `projects`, references use forge slugs, and even an unreferenced
active forge is exported. An export applies back unchanged.

An export writes every active credential, ordered by slug, and each work source and repository names its credential by
slug. A retired credential a live record names is written too, so the document applies, re-enabling it.

Exporting needs `fleet:view` in any project, or across the tenant. Someone who holds it in some projects only gets a
partial document, whichever endpoint serves it: those projects, the work sources and repositories they link, their
scopes, routines and cadences, and every urgency. Each source and repository in it names no forge or credential, and
`omitted` lists the sections left empty: `forges`, `credentials`, `secrets` and `settings`. It is a copy to read, never
to apply: an apply of a document that carries `omitted`, whatever its value and whoever applies it, is refused `422` at
`omitted` with the type `partial_export`. No export of the whole tenant carries the field.

## Recording

An apply writes its rows to the [change log](./config-changes.md) with the `apply` door, and every row one apply writes
carries the same `apply_id`. [Who may apply](#who-may-apply) says what applying needs, and [Export](#export) what
exporting does.
