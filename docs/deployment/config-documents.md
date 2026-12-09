# Configuration documents

A configuration document declares forges, credentials, work sources, repositories, projects, urgencies, the tenant's
settings, scopes, routines, and cadences in one YAML, JSON, or TOML file. `blizzard hub config apply` reconciles the
hub's stored records to it in a single transaction, and `blizzard hub config export` writes the current records back out
as a document.

```bash
blizzard hub config apply config.yaml --dry-run
blizzard hub config apply config.yaml
blizzard hub config export --format json > config.json
```

This is a **tenant** document: its `settings` section sets the tenant default urgency, not hub-wide operational
settings. For those, use the separate [hub settings document](./hub-settings.md#documents-and-history).

## The document

```yaml
version: 2
forges:
  - slug: github
    kind: github
    api_base: https://api.github.com
secrets: [gh-token]
work_sources:
  - slug: blizzard
    name: Blizzard
    provider: github
    locator: paul-gross/blizzard
    forge: github
    secret: gh-token
    annotate: true
repositories:
  - slug: blizzard
    name: Blizzard
    forge: github
    owner: paul-gross
    repo: blizzard
    base_branch: master
    secret_name: gh-token
    landing_policy: merge-on-checks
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

`version` is `2` or `3` ([version 3](#version-3) declares credentials): a document with any other `version`, or none, is
refused `422 config_version_retired` at `version`, naming both. Version 1, whose entries carried the forge's address in
place of `forge`, is retired ([upgrade.md](../upgrade.md#forges-replace-the-address-fields)). Each entry carries the
fields its own record takes, so [work sources](./work-sources.md), [repositories](./repositories.md),
[scopes and routines](./routines-and-scopes.md), and [cadences](./cadences.md) own the field meanings, and
`GET /api/config/schema/work-sources`, `/repositories`, `/scopes`, `/routines`, and `/cadences` serve each entry's JSON
Schema, and `/api/config/schema/forges` serves forge entries — each at `?version=2`, the default, or `?version=3`; any
other version is refused `config_version_retired`. An unknown field is refused. `secrets` lists secret names that must
already exist and be active; a document never carries a secret's value, so set one first with
`blizzard hub secret create`. A version-2 document names no credential: each source and repository it applies acts with
the `github.token` credential reading its secret, and [credentials.md](./credentials.md) owns credentials and rebinding
a record to another one.

A scope entry is keyed by its `slug`, and so is a routine entry; a routine's `name` is its editable display name. An
entry states its `slug`, its `name`, or both. A `name`-only entry is the older form, deprecated and removed in 0.6: it
is keyed by the name as the slug, and it never touches the stored display name, so re-applying it after an operator
renamed the routine leaves that name alone. An entry that states `slug` and `name` sets the display name. A routine's
`scopes` states its linked scope set, its default scope always among it; an entry that leaves `scopes` out keeps the
stored set. Every scope a routine entry names, as its `default_scope_slug` or in `scopes`, must be stored already or
declared in the same document's `scopes` section, and its `graph_name` must name an enabled graph when the entry creates
the routine or moves it to another graph; otherwise the entry is refused. An apply never creates a scope the document
does not declare.

A routine's `default_urgency` and a chore's `urgency` name an urgency by slug, and each must name one stored already or
declared in the same document's `urgencies` section; one naming neither is refused `422 urgency_unknown`, and one naming
a retired urgency `422 urgency_retired`. These are the only references a cadence entry is refused for. Export writes
both as slugs.

A work source entry and a repository entry are each keyed by its `slug`; its `name` is the display name, the slug when a
new record's entry leaves it out and as stored when an existing record's does. An entry without a `slug` is refused
`422` naming the field: the key that was a work source's or a repository's `name` is its `slug` now. A slug a record of
the same kind has left is refused `422`, naming that record: name it by its current slug
([work-sources.md](./work-sources.md#naming-a-work-source), [repositories.md](./repositories.md#naming-a-repository)). A
work source entry whose slug is `hub`, the built-in source's, is refused `422` at its `slug`. A repository entry may
carry `landing_policy`, `allow_no_ci`, and `park_timeout_hours` ([repositories.md](./repositories.md#fields)); an
unknown policy, or one the repository's forge cannot honour, is refused `422` at the entry's `landing_policy`.
`allow_no_ci` defaults to false on creation; explicitly set it to true only for a repository intentionally without CI.
An omitted field on an existing record leaves its setting alone. See
[delivery policy](./delivery-policy.md#checks-and-missing-ci) for the grace period and recovery of an in-flight visit.

A work source or repository entry names its forge with `forge`, an id or a slug; the forge carries the API and web
origins, so an entry carrying `forge_api_url`, `api_base`, or `web_base` is refused as an unknown field.

A forge entry is keyed by `slug` and carries `kind`, `api_base`, and optional `name` and `web_base`. The kind of an
existing forge cannot change. A slug another forge left is refused, naming its holder. Forge entries reconcile after the
secret check and before sources and repositories, so those entries may name a forge declared in the same file.
[forges.md](./forges.md) owns the forge record.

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
document order; one it holds is edited in the fields the entry states, and `null` on `emoji` or `icon` clears the mark.
An entry naming a retired urgency is refused `422 urgency_retired` rather than enabled: enabling an urgency is
`blizzard hub urgency enable`. A stated `urgency_order` is the whole live order, most urgent first, naming every urgency
live once the apply has run exactly once, else it is refused `422 urgency_order_incomplete`; left out, the order stands.
A stated `settings.default_urgency` sets the tenant's default. An order or default naming an urgency neither stored nor
declared is refused `422 urgency_unknown`, and one naming a retired urgency `422 urgency_retired`. An apply never
retires an urgency. The three sections apply in that order, after the projects and before the scopes and the routines.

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

## Version 3

A version-3 document has every section of version 2 and a `credentials` section, and each work source and repository
entry names the credential it acts with as `credential`, an id or a slug, in place of version 2's `secret` and
`secret_name`:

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
    provider: github
    locator: paul-gross/blizzard
    forge: github
    credential: deploy
repositories:
  - slug: blizzard
    forge: github
    owner: paul-gross
    repo: blizzard
    base_branch: master
    credential: deploy
```

A credential entry is keyed by its `slug` and carries `forge`, an id or a slug, `binding`, `secret`, `settings`, and an
optional `name`. `GET /api/config/schema/credentials?version=3` serves its JSON Schema; at version 2 there is none, so
it answers `404 config_schema_not_found`. A stored credential's `forge` and `binding` never change: an entry stating
another is refused `422 credential_binding_immutable` at that field. An entry acting as an authority another credential
on its forge holds is refused `422 credential_authority_taken` at its `secret`, and a slug another credential left
`422 value_error` at its `slug`, naming that credential. A secret move rewrites the secret of every record acting with
the credential in the same transaction. An apply never retires a credential the document leaves out.

Credential entries reconcile after the forges and the secret check and before the work sources and repositories, so a
referrer may name a credential declared in the same file. A referrer acts with the credential it names, as the apply
leaves it, and holds that credential's secret. One naming a credential neither stored nor declared, or a retired one, is
refused `422 credential_unavailable` at its `credential`, and one naming a credential of another forge
`422 credential_forge_mismatch`. A repository entry must name a credential; a work source entry may leave it out, or
state `null`, to create a source acting with none or to keep a stored source's. A version-3 entry carrying `secret` or
`secret_name` is refused as an unknown field.

In a version-2 document, a repository's `secret_name` or a work source's `secret` that differs from the record's
resolves, in the apply's transaction, to the `github.token` credential reading that secret on the entry's forge, created
when there is none. A field equal to the record's leaves its credential as stored, so a version-2 document re-applied
over the same records changes nothing.

An entry whose old field resolves this way, naming no `credential`, gets the answer the repository route gives. The
apply answers `Deprecation: true` and one `warnings` entry per such field. It also records one `config-old-field-used`
event per field once it commits. A dry run answers the same header and warnings and records no event, because it commits
nothing. `blizzard hub config apply` prints each warning to stderr.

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

## Dry run

`--dry-run`, or `?dry_run=true` over HTTP, runs the same transaction and rolls it back. It reaches every refusal a real
apply reaches and prints the same outcome rows the real apply that follows would, and it writes no change rows.

The response lists `outcomes`, each with a `kind`, `key`, `op` and the changed fields. A real apply also returns an
`apply_id`; a dry run returns `null`.

## Export

`config export` prints every active forge, work source, repository, scope, routine, and cadence with every field, every
live urgency in order with its icon's bytes, the `urgency_order`, and the `settings` naming the default (a routine with
both its `slug` and `name`), and every active secret name, as a document that applies back as a no-op. `--format` is
`yaml` (the default) or `json`. Retired records are left out, because applying one would enable it again. Each work
source and repository is written with its `slug` and `name`, each repository with its `landing_policy`, `allow_no_ci`,
and any `park_timeout_hours`, and each project's `color`, `sources` and `repositories` as slugs. A project that ranks a
repository also gets its `landing_order`; one that ranks nothing gets none. A project with a link that names its own
base branch gets its `repository_branches`; one whose links all inherit gets none. The built-in `hub` work source is
never exported.

An export is a version-2 document by default, from the CLI and from `GET /api/config/export` alike; `--version 3`, or
`?version=3`, writes version 3, and any other version is refused `config_version_retired`. `forges` follows `projects`,
references use forge slugs, and even an unreferenced active forge is exported. An export applies back unchanged.

A version-3 export writes every active credential, ordered by slug, and each work source and repository names its
credential by slug. A record acting with no credential but holding a secret names the credential its secret would
resolve to; when no such credential exists yet, the export declares the one an apply of the document creates, and writes
nothing itself. A retired credential a live record names is written too, so the document applies, re-enabling it.

## Recording

An apply writes its rows to the [change log](./config-changes.md) with the `apply` door, and every row one apply writes
carries the same `apply_id`. Applying needs the `config:edit` permission, and exporting needs `fleet:view`.
