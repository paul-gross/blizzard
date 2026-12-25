# The structural-gate channel

`ast-grep` rules that gate a structural invariant no type-checker or test suite reaches directly — matched against real
Python syntax rather than text. `rules/` holds one YAML file per rule; `rule-tests/` pins each rule's positive and
negative shape with `ast-grep test`'s own `valid:`/`invalid:` fixtures and snapshots.

`sgconfig.yml` at the repo root points here (`ruleDirs`/`testConfigs`); `mise run structural-gate` and
`scripts/ci-gate.sh` both run the scan defined by `mise run structural-gate` — the `--error=unused-suppression` flag is
load-bearing: without it a stale `# ast-grep-ignore` comment goes unreported instead of failing the gate — then
`ast-grep test`, so a `rule-tests/` fixture or snapshot regression fails the same gate as a live violation. The scan
disregards ignore files, as pyright does, and prunes pyright's generated and dependency trees explicitly.

## Rules

- **`bzh:cli-refusal-body-confined`** (`rules/cli-refusal-body-confined.yml`) — a CLI command reads a refusal's `detail`
  only through `winter_fleet.cli.refusal`, never directly from `resp.json()` or from a variable assigned that result in
  the same function. It also fails three shapes beside `refusal_of`: a `$R.status_code` read in a function that passes
  `$R` to `refusal_of`; a comparison of `$R.status_code` in a function that assigns `$R` from `daemon.send(…)`,
  `daemon.send_to_host(…)` or `daemon.client.$M(…)`, a conditional expression included, since the runner's local API
  refuses with a problem type too; and a `$R.json()` re-read inside an `if` whose condition calls `refusal_of($R)`.
  Scoped to the three CLI trees, with the adapter module ignored. Its prose home is
  `blizzard-context:/architecture/system-shape/fleet-wire.md`.
- **`bzh:hub-cli-answer-decoded`** (`rules/hub-cli-answer-decoded.yml`) — a hub CLI verb reads the hub's success answer
  through the tree's decoder, validated against the route's response model, and never calls `.json()` itself. Scoped to
  `src/winter_fleet/hub/cli/`; the runner and dev CLI trees read through `decode_answer` by their own wrappers. Its
  prose home is `blizzard-context:/architecture/system-shape/fleet-wire.md`.
- **`bzh:domain-takes-objects`** (`rules/domain-takes-objects.yml`) — a domain operation takes an already-loaded object,
  never a raw identifier it resolves itself. The rule's own prose home, including its `Detect`/`Scope` boundary, is
  `blizzard-context:/architecture/repository-access.md#domain-operations-take-objects-bzhdomain-takes-objects`; this
  file states none of that prose, only what the rule mechanically checks:
  - Scoped to `src/winter_fleet/hub/domain/**` and the runner's domain core — every module of a runner layer node
    outside an `internal/` package, one `files:` glob per top-level node with `**/internal/**` ignored — a domain
    operation's own home, not the whole repo. `tests/guards/test_layering.py` holds the runner globs equal to the layer
    table's nodes.
  - A domain *operation* is a public method; a leading-underscore helper is an internal step, not an edge-facing entry
    point, and is exempt even when it shares the same id-in, load-by-id shape.
  - Matches a public method taking a `*_id: str` parameter whose body calls a `get_`/`load_`-prefixed method on `self.*`
    with that same parameter as its first argument, alone or with further arguments, by exact textual identity — a body
    that rebinds the identifier to a new name before passing it on slips past. `ast-grep` has no taint mode; this rule
    is a floor, not a proof.
  - One exemption stands, at `ClaimService.claim` (`src/winter_fleet/hub/domain/execution/claim.py`), reasoned at the
    site with `# ast-grep-ignore: bzh:domain-takes-objects` immediately above the `def`.

- **`bzh:runner-domain-core-disk-calls`** (`rules/runner-domain-core-disk-calls.yml`) — the runner's domain core makes
  none of a named set of direct pathlib disk calls. The rule's prose home is `bzh:domain-core` in
  `blizzard-context:/architecture/clean-architecture.md`; this file states none of that prose, only what the rule
  mechanically checks.
  - Scoped to the runner's domain core: `files:` is one glob per top-level runner layer node, as
    `bzh:domain-takes-objects` derives it, and `ignores:` is `**/internal/**` plus one glob per harness binding package.
    `tests/guards/test_layering.py` holds the globs equal to the layer table's nodes, the files they reach equal to the
    domain-core modules bar the binding packages (on the real tree and a planted one), and the binding ignores equal to
    the harness catalog.
  - Matches a call of `exists`, `is_dir`, `is_file`, `resolve` or `iterdir` with no argument, and of `mkdir`,
    `read_text`, `write_text`, `glob` or `unlink` with any arguments, on any receiver — the call's shape only, with no
    typing. An argument-taking `exists`/`resolve`/… passes; a zero-argument call of a named method on a non-Path
    receiver is matched.
  - Six exemptions stand, the reads of prose shipped inside the package in `src/winter_fleet/runner/harness/preamble.py`
    and `src/winter_fleet/runner/harness/workspace_prompts.py`, each reasoned at the site with
    `# ast-grep-ignore: bzh:runner-domain-core-disk-calls` immediately above the call.

- **`bzh:shared-kernel`** (`rules/shared-kernel.yml`) — a vocabulary a wire model carries is defined once, in
  `src/winter_fleet/foundation/`, never under `wire/`. The rule's prose home is `bzh:shared-kernel` in
  `blizzard-context:/architecture/clean-architecture.md`; this file states none of that prose, only what the rule
  mechanically checks.
  - Scoped to `src/winter_fleet/wire/**`.
  - Matches a class whose bases include `Enum`, `StrEnum` or `IntEnum`, bare or as an attribute (`enum.StrEnum`), and a
    `Literal` of two or more values, whether an annotation, an `X = Literal[...]` alias or a `type X = Literal[...]`
    alias. A single-member `Literal` is a discriminator and passes. A closed vocabulary typed as plain `str` is not
    seen.
  - No exemption stands.

- **`bzh:sweep-acts-in-row-tenant`** (`rules/sweep-acts-in-row-tenant.yml`) — a cross-tenant read builds its statements
  through `OPEN_TENANTS` (or the named opt-out `ALL_TENANTS`) in `src/winter_fleet/hub/store/internal/open_tenants.py`,
  never a raw SQLAlchemy constructor. The rule's prose home is `blizzard-context:/architecture/system-shape/tenancy.md`;
  this file states only what the rule mechanically checks.
  - Scoped to `corpus_rows.py`, the `hub_scoped_*.py` modules, `trace_store.py` and `egress_store.py` under
    `src/winter_fleet/hub/store/internal/`; `open_tenants.py` is the rule's only ignore.
  - Matches a call of `select`, `exists`, `join`, `outerjoin`, `union` or `union_all`, bare or as an attribute of `sa`
    or `sqlalchemy`. The same names called on a builder pass.

- **`bzh:cli-httpx-confined`** (`rules/cli-httpx-confined.yml`) — the CLI trees import httpx2 only in
  `src/winter_fleet/cli/collaborators.py`, which builds the client factory and re-exports the httpx2 types the commands
  name. The rule's own prose home is `blizzard-context:/architecture/clean-architecture.md` § Dependency injection; this
  file states none of that prose, only what the rule mechanically checks.
  - Scoped to `src/winter_fleet/cli/**`, `src/winter_fleet/hub/cli/**` and `src/winter_fleet/runner/cli/**`, except
    `src/winter_fleet/cli/collaborators.py`.
  - Matches `import httpx2`, `import httpx2 as …`, `from httpx2 import …` and `from httpx2.<module> import …`, including
    under `TYPE_CHECKING`.

- **`bzh:cli-patch-not-seam`** (`rules/cli-patch-not-seam.yml`) — a test does not patch a name inside a CLI module by
  its dotted path. The rule's own prose home is `blizzard-context:/architecture/clean-architecture.md` § Dependency
  injection; this file states none of that prose, only what the rule mechanically checks.
  - Scoped to `tests/**`.
  - Matches a `setattr` call whose first argument is a string literal naming a `blizzard.` path with a `cli` segment.

- **`bzh:config-codec`** (`rules/config-codec.yml`) — PyYAML is imported only by the strict YAML binding of the config
  codec. The rule's own prose home is `blizzard-context:/architecture/system-shape/configuration.md`; this file states
  none of that prose, only what the rule mechanically checks.
  - Scoped to `src/winter_fleet/**`, except `src/winter_fleet/hub/documents/internal/**`.
  - Matches `import yaml`, `import yaml as …`, `from yaml import …`, and `from yaml.<module> import …`.

- **`bzh:config-key-declared`** (`rules/config-key-declared.yml`) — a daemon reads a config document's keys only through
  its declared registry. The rule's own prose home is `blizzard-context:/architecture/system-shape/configuration.md`;
  this file states none of that prose, only what the rule mechanically checks.
  - Scoped to `src/winter_fleet/runner/**` and `src/winter_fleet/hub/**`, except
    `src/winter_fleet/runner/config_table.py`, `src/winter_fleet/hub/config.py`,
    `src/winter_fleet/hub/domain/runners/version_window.py`, and
    `src/winter_fleet/hub/documents/internal/toml_codec.py`.
  - Matches `import tomllib`, `import tomllib as …` and `from tomllib import …`.

- **`bzh:runner-child-launch`** (`rules/runner-child-launch.yml`) — every child the runner launches goes through the
  launch seam in `runner/process`. The rule's own prose home is
  `blizzard-context:/architecture/system-shape/worker-boundary.md`; this file states none of that prose, only what the
  rule mechanically checks.
  - Scoped to `src/winter_fleet/runner/**`, `src/winter_fleet/foundation/**` and `src/winter_fleet/hub/**`, except
    `src/winter_fleet/runner/process/**` (the seam and its driver) and the colocated `store/migrations/tests/**` trees,
    which are test code. The hub launches no child at all.
  - Matches `import subprocess`, `import pty` (bare or aliased), and `from subprocess import …` / `from pty import …`.
    `asyncio.create_subprocess_*`, `os.spawn*`, `os.system` and `os.fork` are not matched — a floor, not a proof.
  - No exemption stands.

- **`bzh:retired-locators`** (`rules/retired-locators.yml`) — no code names a retired services bag, request-time locator
  or legacy registration. The rule's prose home is `bzh:dependency-injection` in
  `blizzard-context:/architecture/clean-architecture.md`; this file states none of that prose, only what the rule
  mechanically checks.
  - Scoped to `src/winter_fleet/**/*.py`, with no ignores.
  - Matches any identifier naming a hub services bag (`TenantServices`, `HubServices`, `TenantStores`, `HubCore`,
    `TenantCache`, `ServedTenant`, `TenantServing`, `IOpenTenantServices`, `TenantServicesOpener`, `TenantServiceParts`,
    `Services`, `Hub`, `hub_services`, `tenant_services`, `ChunkReadStores`), `RunnerWiring`, `HostedServices` or
    `LegacyRegistry` (an import, a type, a call, an attribute, a definition); any attribute read `$X.seams`; and any
    `$X.leaf(...)` or `$X.bag(...)` registration. Typed loop contexts and lifecycle owners are not bags.
  - No exemption stands.

- **`bzh:registry-child-open-confined`** (`rules/registry-child-open-confined.yml`) — no code opens a child scope on its
  owner directly; the `open_child` function is the one door. The rule's prose home is `bzh:dependency-injection` in
  `blizzard-context:/architecture/clean-architecture.md`; this file states none of that prose, only what the rule
  mechanically checks.
  - Scoped to `src/winter_fleet/**/*.py` and `tests/**/*.py`.
  - Matches any method call `$X.open_child(...)`; the bare function call `open_child(parent, ...)` is unmatched.
  - Ignores `src/winter_fleet/foundation/registry/**` and `tests/unit/foundation/registry/**` — the registry package and
    its own unit tests. No other exemption stands.

- **`bzh:runner-cli-retired-entrypoints`** (`rules/runner-cli-retired-entrypoints.yml`) — no runner CLI module calls or
  imports a retired CLI-edge store-factory entrypoint. The rule's prose home is `bzh:dependency-injection` in
  `blizzard-context:/architecture/clean-architecture.md`; this file states none of that prose, only what the rule
  mechanically checks.
  - Scoped to `src/winter_fleet/runner/cli/**/*.py`, with no ignores.
  - Matches a call, bare or through an attribute, and a `from … import` (aliased or not) of `read_stores`,
    `read_host_stores`, `build_read_stores`, `build_host_read_stores`, `build_settings_stores`,
    `build_host_settings_store`, `runner_admission`, `stored_hub_token`, `build_runner_transfer`,
    `build_runner_removal`, `build_runner_store_files`, `build_runner_ingest` or `seeded_records`. A bare identifier,
    such as a `read_stores` local, and a longer name, such as `runner_admission_store(...)`, are unmatched.
  - No exemption stands.

- **`bzh:runtime-owner-params`** (`rules/runtime-owner-params.yml`) — no consumer takes a runtime lifecycle owner as a
  parameter or holds one as a field. The rule's prose home is `bzh:dependency-injection` in
  `blizzard-context:/architecture/clean-architecture.md`; this file states none of that prose, only what the rule
  mechanically checks.
  - Scoped to `src/winter_fleet/**/*.py`, ignoring the host's lifecycle roots and its runner lifecycle; the rule file's
    `ignores` is the one list of them.
  - Matches a typed parameter (with or without a default) or an annotated assignment (a dataclass field, a class or
    module attribute) whose annotation names `HostProcess` or `RunnerProcess` anywhere — bare, in a union or a generic,
    or inside a string annotation. Naming either outside an annotation, such as `resolver.get(HostProcess)`, is
    unmatched, and typed driver state such as `LoopContext` passes.
  - No exemption stands.

- **`bzh:loop-steps-no-store-reads`** (`rules/loop-steps-no-store-reads.yml`) — a phase in the runner loop's `steps.py`
  delegates to a lifecycle step and reads no store itself; the read belongs in the step it delegates to, which takes its
  own narrow seam (`bzh:narrow-seams`).
  - Scoped to `src/winter_fleet/runner/loop/steps.py`.
  - Matches `$C.stores.$M` and `$C.host_stores.$M` — any attribute read off a context's store bundle, such as
    `self.ctx.stores.x` or `ctx.host_stores.x`. A delegating call such as `AdvanceSweep(self.ctx).run()` is unmatched.
  - No exemption stands.

- **`bzh:property-delegates`** (`rules/property-delegates.yml`) — a property body only delegates. The rule's own prose
  home is `blizzard-context:/standards/python.md#a-property-body-only-delegates-bzhproperty-delegates`; this file states
  none of that prose, only what the rule mechanically checks.
  - Scoped to `src/winter_fleet/**`.
  - Matches a function decorated with `@property`, `@cached_property`, `@functools.cached_property`, or `@<name>.setter`
    / `@<name>.deleter` — alone or stacked — whose body holds, at any depth, an `if`, conditional expression, `match`,
    comprehension `if`, `and`/`or`/`not`, or comparison. A plain method and a lone `@staticmethod`/`@classmethod` are
    unmatched.
  - Every site that predates the rule is recorded debt, allowlisted by a trailing
    `# ast-grep-ignore: bzh:property-delegates` on its `def` line. Under `--error=unused-suppression` the list only
    shrinks.

- **`bzh:strict-types`** (`rules/strict-types.yml`) — every Python tree keeps every strict diagnostic visible. The
  rule's own prose home is `blizzard-context:/standards/python.md#strict-types-bzhstrict-types`; this file states none
  of that prose, only what the rule mechanically checks.
  - Scoped to repository-owned Python, including root scripts, exemplars and colocated migration tests; dependency,
    cache, dot-directory and generated build output are excluded.
  - Matches a comment containing `type: ignore`, bracketed or bare, and a comment that is a `# pyright: basic` or
    `# pyright: standard` file header. A rule-named `# pyright: ignore[<rule>]` and a `# pyright: <rule>=false` header
    are unmatched.
  - No exemption stands.

- **`bzh:subscriptions-no-write`** (`rules/subscriptions-no-write.yml`) — blizzard never opens a subscription credential
  file for writing: the vendor CLI owns its own lock, atomic write, and refresh-token rotation, and a second writer
  risks corrupting the file mid-refresh or invalidating the login it just renewed.
  - Scoped to `src/winter_fleet/runner/subscriptions/**` — every sampler and renewer binding's own home.
  - Matches `.write_text(`, `.write_bytes(`, `open($PATH, $MODE, ...)` and `$PATH.open($MODE, ...)` (further arguments
    allowed) whose mode string contains `w`, `a`, `x`, or `+`, any `os.open` carrying a write flag (`O_WRONLY`,
    `O_RDWR`, `O_CREAT`, `O_APPEND`, `O_TRUNC`), and any `os.replace` or `os.rename`. A read (`open(path)`,
    `open(path, "r")`, `path.read_text()`, `os.open(path, os.O_RDONLY)`) is unmatched. A keyword `mode=` and `os.fdopen`
    are not matched — a floor, not a proof.
  - No exemption stands; nothing in `runner/subscriptions/` opens a credential file for writing today.

- **`bzh:store-exclusive-write`** (`rules/store-exclusive-write.yml`) — an in-process lock in `hub/` cannot enforce an
  exactly-one-wins decision once more than one hub process shares a store. The rule's own prose home is
  `blizzard-context:/architecture/system-shape/exclusive-writes.md`; this file states none of that prose, only what the
  rule mechanically checks.
  - Scoped to `src/winter_fleet/hub/**` — the whole hub, not just its domain layer.
  - Matches imports of `threading`, including aliases and `from`-imports; it does not determine what the lock protects.
  - Legitimate in-process locks carry an `ast-grep-ignore` comment at the import, with the reason at the site.

- **`bzh:hub-store-adapter-imports`** (`rules/hub-store-adapter-imports.yml`) — a store adapter does not import a
  sibling adapter to perform another repository's mutation. The prose home is `bzh:sibling-adapter-independence` in
  `blizzard-context:/architecture/repository-access.md`.
  - Scoped to `src/winter_fleet/hub/store/internal/**`, `*factory.py` composition roots exempt.
  - Matches an absolute or relative import of a `*_store` module, by `from` or plain `import`, including
    `from . import x_store`. Shared plumbing modules (`chunk_rows`, `newest_fact`, `store.locking`,
    `store.transactions`) are not adapters and do not match.
  - A remaining import carries a reasoned `ast-grep-ignore` at the site naming what it does: a read, a shared helper, or
    a declared exception of `bzh:sibling-adapter-independence`. A new one without that reasoning fails the gate.

- **`bzh:store-no-for-update`** (`rules/store-no-for-update.yml`) — a guarded write never takes its lock with
  `.with_for_update()`: it renders nothing on SQLite. The prose home is the `bzh:store-exclusive-write` rule's **Do** in
  `blizzard-context:/architecture/system-shape/exclusive-writes.md` (a no-op `UPDATE` before decision guard reads).
  - Scoped to `src/winter_fleet/hub/**`; matches any `$X.with_for_update($$$)` call.

- **`bzh:store-refuses-stale`** (`rules/store-refuses-stale.yml`) — a store write or guard helper never refuses on a
  status-family fact (terminal, retired, closed, live, open turn); the domain unit that read the fact under the key's
  lock owns that refusal. The prose home is the `bzh:store-refuses-stale` rule's **Detect** in
  `blizzard-context:/architecture/system-shape/exclusive-writes.md`.
  - Scoped to `src/winter_fleet/hub/store/internal/**`.
  - Matches a call to one of the listed status-family helpers (the rule file's `utils` list is the reach) inside a
    `with … .write(…)` block, or inside a guard helper named `fence`, `mint_admission` or `_check_*`.
  - Does not reach a call made inline in a domain unit, one level below a helper, a write opened through
    `connection_in(…, write=True)`, or a status judgment spelled without a listed helper — a floor, not a proof.
  - Exemption standing: `SecretStore.replace` projects the retired fact into its returned metadata while the write
    refuses on the revision alone; it carries a reasoned `ast-grep-ignore`.

- **`bzh:publish-after-commit`** (`rules/publish-after-commit.yml`) — a store adapter does not publish or import the
  event broker. The prose home is `bzh:publish-after-commit` in `blizzard-context:/architecture/repository-access.md`.
  - Scoped to `src/winter_fleet/hub/store/**` and `src/winter_fleet/runner/store/**`.
  - Matches a `publish` or `publish_*` call, an import of `winter_fleet.hub.events`,
    `winter_fleet.hub.domain.chunk.event_log`, `winter_fleet.hub.delivery.flow_changes` or `winter_fleet.runner.events`,
    and an import of a name ending `Publisher`, `Broker` or `Brokers`.
  - The observability log (`IReadHubEventLog`) is a store-backed read port and does not match. A publish inside a domain
    unit's `with … begin()` block is outside the store scope and stays judged at review.
  - No exemption stands.

- **`bzh:store-newest-read-limited`** (`rules/store-newest-read-limited.yml`) — a newest-per-key store read bounds its
  statement with `.limit(...)` rather than pulling a key's whole history to keep one row. The related rule is
  `bzh:newest-per-key-read`; this rule covers only the crisp sub-shape below and does not replace it.
  - Scoped to `src/winter_fleet/hub/store/internal/**` and `src/winter_fleet/runner/store/internal/**`.
  - Matches a function that contains a `.desc()` ordering and a `.first()` or `[0]` take and contains no `.limit(...)`.
    The Python-fold variant (select all rows, overwrite into a dict) and the walk-to-first-non-retired variant are not
    matched — a floor, not a proof.
  - No exemption stands.

- **`bzh:seam-answers-binding-facts`** (`rules/seam-answers-binding-facts.yml`) — a binding's config name is compared
  only at its selection point; every other consumer asks the seam for the binding's fact (`IWorkspaceProvider`, the
  harness catalog's declarations). The rule's own prose home is `blizzard-context:/architecture/system-shape.md`; this
  file states none of that prose, only what the rule mechanically checks:
  - Scoped to `src/winter_fleet/**`, excluding the selection points, the bindings' own modules and every `migrations/`
    tree — the rule file's `ignores` list them. The harness ids in its `ignores` and its regexes are held to the
    catalog's by a unit test (`test_layering.py`), so the rule names no binding this file could drift from.
  - Matches a comparison (`==`, `!=`, `in`, `not in`, …) with a `workspace_provider` name or attribute as an operand, or
    with a harness-id string literal as an operand, directly or inside a literal set, tuple or list. A registry lookup
    keyed by the name is unmatched. A name rebound to another variable before the comparison slips past — a floor, not a
    proof.
  - No exemption stands.

- **`bzh:statement-scoped-streaming`** (`rules/statement-scoped-streaming.yml`) — streaming is requested per statement,
  never on a connection, where it outlives the read and breaks the writes that follow it on Postgres. The prose home is
  the `bzh:sql-portable` rule's **Detect** in `blizzard-context:/standards/persistence.md`.
  - Scoped to `src/**`.
  - Matches any `.execution_options(...)` call passing `yield_per=` or `stream_results=` as a keyword, through a
    dict-literal splat with a string-literal key (`**{"yield_per": n}`), or through an opaque splat (`**opts`, any `**`
    operand that is not a dict literal), whose keys cannot be seen. The one admitted form is the
    `execution_options={...}` argument of a single `execute(...)`. The rule is syntactic and cannot tell a connection
    receiver from a statement receiver, so it admits only that form.
  - Declared limit: a dict-literal splat keyed by a named constant (`**{_SCOPE_OPTION: …}`, as `src/` uses) is admitted,
    because a syntactic rule cannot resolve the constant. A constant naming `yield_per` or `stream_results` is the
    residual lookalike.
  - No exemption stands.

- **`bzh:actors-by-user-id`** (`rules/actors-by-user-id.yml`) — a human route records who acted by the caller's user id,
  never their username. The prose home is `bzh:actors-by-user-id` in
  `blizzard-context:/architecture/system-shape/store-facts.md`.
  - Scoped to `src/winter_fleet/hub/api/**`, with the sign-in and session modules (`auth_session.py`,
    `fleet_sign_ins.py`, `idp.py`, `me.py`) ignored, since the sign-in log keeps usernames, and the id-to-name resolvers
    (`usernames.py`, `user_names.py`).
  - Matches any `.username` read, whatever the caller is bound to (`identity`, `actor`, a principal, a local alias),
    unless the nearest call enclosing it is a `publish…` call or it is a `shown_as=` argument, which name the caller on
    a live update, or it is a `username=` argument of a `…View(...)` constructor, which renders a person's own username
    field. A write nested inside a publish call's arguments, or given a `username=` keyword, is matched.
  - A `shown_as=` argument passes whatever call takes it, so a write whose parameter is named `shown_as` slips past — a
    floor, not a proof.
