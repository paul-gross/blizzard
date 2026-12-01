import type { Forge } from '../../forge/forge.domain';
import type { Credential } from '../credentials/credential.domain';
import type { Repository } from '../repositories/repository.domain';
import type { Secret } from '../secrets/secret.domain';
import type { WorkSource } from '../work-sources/work-source.domain';

/** What every record card shows: its name, the route that opens it, and whether it is retired. */
interface RecordCardBase {
  readonly name: string;
  /** The router commands that open the record, or `null` for a plain name. */
  readonly route: readonly string[] | null;
  readonly retired: boolean;
}

/** The branch a repository card shows: its own base branch, or a project link's effective branch and marker. */
export interface RepositoryCardBranchVm {
  readonly name: string;
  /** `base` for the repository's own base branch; a project link marks it inherited or override. */
  readonly marker: 'base' | 'inherited' | 'override';
}

export interface RepositoryCardVm extends RecordCardBase {
  readonly type: 'repository';
  /** `owner/repo`. */
  readonly locator: string | null;
  readonly forge: string | null;
  readonly branch: RepositoryCardBranchVm | null;
}

export interface WorkSourceCardVm extends RecordCardBase {
  readonly type: 'work_source';
  readonly provider: string | null;
  readonly locator: string | null;
  readonly forge: string | null;
  /** What the hub may do on the source — `annotates`, `edits` — empty for neither or while unresolved. */
  readonly flags: readonly string[];
  readonly builtIn: boolean;
}

export interface ForgeCardVm extends RecordCardBase {
  readonly type: 'forge';
  readonly kind: string | null;
  readonly host: string | null;
}

export interface CredentialCardVm extends RecordCardBase {
  readonly type: 'credential';
  readonly binding: string | null;
  readonly forge: string | null;
}

export interface SecretCardVm extends RecordCardBase {
  readonly type: 'secret';
  readonly references: number | null;
}

/** A card for a kind with no typed card: name, and an optional detail line. */
export interface PlainCardVm extends RecordCardBase {
  readonly type: 'plain';
  readonly detail: string | null;
}

export type RecordCardVm = RepositoryCardVm | WorkSourceCardVm | ForgeCardVm | CredentialCardVm | SecretCardVm | PlainCardVm;

/** The record lists a page already reads, which link cards resolve against. Any may be absent or unread. */
export interface RecordCardCatalogues {
  readonly repositories?: readonly Repository[];
  readonly workSources?: readonly WorkSource[];
  readonly forges?: readonly Forge[];
  readonly credentials?: readonly Credential[];
  readonly secrets?: readonly Secret[];
}

/** A repository card; name-only while `repository` is unresolved. A `branch` from a link context replaces the base branch. */
export function repositoryCard(
  name: string,
  route: readonly string[] | null,
  repository: Repository | undefined,
  branch: RepositoryCardBranchVm | null = null,
): RepositoryCardVm {
  return {
    type: 'repository',
    name,
    route,
    retired: repository?.retired ?? false,
    locator: repository ? `${repository.owner}/${repository.repo}` : null,
    forge: repository?.forge.slug ?? null,
    branch: branch ?? (repository ? { name: repository.baseBranch, marker: 'base' } : null),
  };
}

/** A work source card; the built-in hub source carries no record fields. */
export function workSourceCard(
  name: string,
  route: readonly string[] | null,
  source: WorkSource | undefined,
  builtIn = source?.builtIn ?? false,
): WorkSourceCardVm {
  if (!source) {
    return { type: 'work_source', name, route, retired: false, provider: null, locator: null, forge: null, flags: [], builtIn };
  }
  return {
    type: 'work_source',
    name,
    route,
    retired: source.retired,
    provider: source.provider,
    locator: source.locator,
    forge: source.forgeSlug,
    flags: [source.annotate ? 'annotates' : null, source.edit ? 'edits' : null].filter((flag): flag is string => flag !== null),
    builtIn,
  };
}

/** The host of a URL, or the text as given when it does not parse. */
function hostOf(url: string): string {
  try {
    return new URL(url).host || url;
  } catch {
    return url;
  }
}

export function forgeCard(name: string, route: readonly string[] | null, forge: Forge | undefined): ForgeCardVm {
  return {
    type: 'forge',
    name,
    route,
    retired: forge?.retired ?? false,
    kind: forge?.kind ?? null,
    host: forge ? hostOf(forge.webBase ?? forge.apiBase) : null,
  };
}

export function credentialCard(name: string, route: readonly string[] | null, credential: Credential | undefined): CredentialCardVm {
  return {
    type: 'credential',
    name,
    route,
    retired: credential?.retired ?? false,
    binding: credential?.binding ?? null,
    forge: credential?.forgeSlug ?? null,
  };
}

export function secretCard(name: string, route: readonly string[] | null, secret: Secret | undefined): SecretCardVm {
  return {
    type: 'secret',
    name,
    route,
    retired: secret?.retired ?? false,
    references: secret ? secret.references.length : null,
  };
}

/** A link to `key` of `kind` as its typed card, resolved against `catalogues` — name-only while unresolved. */
export function recordCard(
  kind: string,
  key: string,
  name: string,
  route: readonly string[] | null,
  catalogues: RecordCardCatalogues,
  detail: string | null = null,
): RecordCardVm {
  switch (kind) {
    case 'repository':
      return repositoryCard(name, route, catalogues.repositories?.find((record) => record.id === key));
    case 'work_source':
      return workSourceCard(name, route, catalogues.workSources?.find((record) => (record.id ?? record.name) === key));
    case 'forge':
      return forgeCard(name, route, catalogues.forges?.find((record) => record.id === key));
    case 'credential':
      return credentialCard(name, route, catalogues.credentials?.find((record) => record.id === key));
    case 'secret':
      return secretCard(name, route, catalogues.secrets?.find((record) => record.name === key));
    default:
      return { type: 'plain', name, route, retired: false, detail };
  }
}
