import * as fs from 'node:fs';
import * as path from 'node:path';
import { runDir } from './env';
import { startForge } from './daemons/forge';
import { startHub } from './daemons/hub';
import { startIdp } from './daemons/idp';
import { type DaemonRecord, type LiveDaemon, recordOf, stopDaemon } from './daemons/process';
import { HubInternal } from './client/internal';
import { egressDirectory } from './egress';
import { hubTemplate } from './init-templates';
import { expandProfile, type TomlTable } from './profiles';

/** The fixture secret the fixture credential reads; the forge accepts any token. */
export const FIXTURE_SECRET = 'fixture-forge-token';
/** The `github.token` credential on the fixture forge, reading the fixture secret, that every fixture work source and
 * repository names. */
export const FIXTURE_CREDENTIAL = 'fixture-forge-token';
/** The fixture secret's value, the token the hub sends its forge; a spec arming `strict_tokens` registers it. */
export const FIXTURE_TOKEN = 'fixture-token';
/** The forge every fixture repository and work source of a hub names: the hub's own mock forge. */
export const FIXTURE_FORGE = 'fixture-forge';
/** The fixture credential's document entry. */
export const FIXTURE_CREDENTIAL_ENTRY = {
  slug: FIXTURE_CREDENTIAL,
  forge: FIXTURE_FORGE,
  binding: 'github.token',
  secret: FIXTURE_SECRET,
};
export const COMMON_OWNER = 'blizzard';
export const COMMON_REPOSITORY = 'common';
/** The work-source slug whose token prefix an ingest names, `<slug>:<number>`. */
export const COMMON_SOURCE = 'common';

/**
 * What a hub's configuration says about authentication, when it is on: the superuser the hub bootstraps, the providers
 * it declares, and, once the superuser has signed in, the session and the user id every admin-acting client carries.
 */
export interface HubAuth {
  /** `auth.superuser`; absent when the profile names none. */
  superuser?: string;
  providers: string[];
  /** The superuser's `bz_session` value. Written by the setup project on a shared hub; a fresh hub signs in on demand. */
  session?: string;
  userId?: string;
}

/** The auth record of a profile as the hub reads it, or `undefined` when authentication is off (`auth.mode` unset or `none`). */
export function authOf(profile: TomlTable): HubAuth | undefined {
  const auth = profile.auth;
  if (typeof auth !== 'object' || auth === null || Array.isArray(auth)) return undefined;
  const { mode, superuser, oauth } = auth as { mode?: unknown; superuser?: unknown; oauth?: unknown };
  if (typeof mode !== 'string' || mode === 'none') return undefined;
  const declared = typeof oauth === 'object' && oauth !== null ? (oauth as { provider?: unknown }).provider : undefined;
  const providers = Array.isArray(declared) ? declared.flatMap((entry) => (typeof (entry as TomlTable).name === 'string' ? [(entry as TomlTable).name as string] : [])) : [];
  return { superuser: typeof superuser === 'string' ? superuser : undefined, providers };
}

/** One hub with the mock forge and stub IdP beside it, and the tenant a shared hub's tests act in. */
export interface HubCoordinates {
  index: number;
  url: string;
  forgeUrl: string;
  idpUrl: string;
  /** The common tenant's id; absent on a fresh hub, whose seeded tenant is its only one. */
  commonTenantId?: string;
  /** Present only when the hub's configuration turns authentication on; the one way to ask whether it is. */
  auth?: HubAuth;
  /** The directory `${egress}` expands to in the hub's profile. */
  egressPath: string;
  /** The directory the hub's forge keeps its bare repositories in, `<owner>/<name>.git` below it. */
  originsPath: string;
  logPath: string;
  forgeLogPath: string;
  daemons: DaemonRecord[];
}

/** What `setup-<project>` writes to `.run/<run-id>/hubs/<project>.json` and the `hub` fixture reads. */
export interface ProjectHubs {
  project: string;
  hubs: HubCoordinates[];
}

export function hubsFile(project: string): string {
  return path.join(runDir(), 'hubs', `${project}.json`);
}

export function readProjectHubs(project: string): ProjectHubs {
  const file = hubsFile(project);
  if (!fs.existsSync(file)) {
    throw new Error(`${file} does not exist; the setup-${project} project writes it, so select ${project} with its setup.`);
  }
  return JSON.parse(fs.readFileSync(file, 'utf8')) as ProjectHubs;
}

/** A started stack: its coordinates, and the hub's live handle, which a fresh hub's lifecycle holds. */
export interface HubStack {
  coordinates: HubCoordinates;
  hub: LiveDaemon;
  /** The profile as the hub's file was written, `${forge}`, `${idp}` and `${egress}` expanded; a data reset writes it again. */
  profile: TomlTable;
}

/**
 * A hub, a mock forge, and a stub IdP of its own. The forge and IdP start first, so the profile's `${forge}` and
 * `${idp}` expand to their URLs before the hub's file is written, and `${egress}` to the stack's export directory;
 * `hubEnv` reaches the hub process only, and `forgeEnv` the forge's; the IdP has no controlled clock and gets neither. The hub restores the per-run `init` template unless `cold` asks for a real
 * `winter-fleet hub init`.
 */
export async function startStack(dir: string, index: number, profile: TomlTable, hubEnv: Record<string, string> = {}, cold = false, forgeEnv: Record<string, string> = {}): Promise<HubStack> {
  const beside = await Promise.allSettled([startForge(dir, forgeEnv), startIdp(dir)]);
  const running = beside.flatMap((outcome) => (outcome.status === 'fulfilled' ? [outcome.value] : []));
  const failure = beside.find((outcome) => outcome.status === 'rejected');
  if (failure !== undefined) {
    // A start that failed stops the daemons beside it, so none is left running with nothing to stop it.
    await Promise.all(running.map(stopDaemon));
    throw (failure as PromiseRejectedResult).reason;
  }
  const [forge, idp] = running as [DaemonRecord, DaemonRecord];
  let hub: LiveDaemon;
  // The export fails its first pass on a directory that does not exist, so the stack makes the one `${egress}` names.
  fs.mkdirSync(egressDirectory(dir), { recursive: true });
  const expanded = expandProfile(profile, { idp: idp.url, forge: forge.url, egress: egressDirectory(dir) });
  try {
    hub = await startHub(dir, expanded, hubEnv, cold ? undefined : await hubTemplate());
  } catch (error) {
    await Promise.all(running.map(stopDaemon));
    throw error;
  }
  return {
    hub,
    profile: expanded,
    coordinates: {
      index,
      url: hub.url,
      forgeUrl: forge.url,
      idpUrl: idp.url,
      auth: authOf(expanded),
      egressPath: egressDirectory(dir),
      originsPath: path.join(dir, 'origins'),
      logPath: hub.logPath,
      forgeLogPath: forge.logPath,
      // Plain records: the coordinates are serialized to the run's hubs file.
      daemons: [recordOf(hub), recordOf(forge), recordOf(idp)],
    },
  };
}

export async function startHubStack(dir: string, index: number, profile: TomlTable, hubEnv: Record<string, string> = {}): Promise<HubCoordinates> {
  return (await startStack(dir, index, profile, hubEnv)).coordinates;
}

/**
 * Creates the common tenant and furnishes it with what a test needs to make work there and nothing more: the
 * repository `blizzard/common` on the hub's forge, and one apply declaring the forge as the tenant's work source, the
 * repository, and its link to the `default` project. `admin` carries the superuser's session on a hub with authentication
 * on, and `adminUserId` makes the superuser the tenant's admin. The work source and the repository each name a credential, so the
 * tenant holds one fixture secret; nothing furnished here is ever changed again.
 */
export async function furnishCommonTenant(hub: HubCoordinates, admin: HubInternal, adminUserId?: string): Promise<string> {
  const tenant = await admin.createTenant('common', adminUserId);
  await admin.call('POST', '/api/secrets', {
    tenant: tenant.tenant_id,
    body: { name: FIXTURE_SECRET, value: FIXTURE_TOKEN },
  });
  const created = await fetch(`${hub.forgeUrl}/_repos`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ owner: COMMON_OWNER, name: COMMON_REPOSITORY }),
  });
  if (created.status !== 201) throw new Error(`creating ${COMMON_OWNER}/${COMMON_REPOSITORY} answered ${created.status}: ${await created.text()}`);
  await admin.applyConfig(tenant.tenant_id, {
    version: 3,
    secrets: [FIXTURE_SECRET],
    forges: [{ slug: FIXTURE_FORGE, kind: 'github', api_base: hub.forgeUrl }],
    credentials: [FIXTURE_CREDENTIAL_ENTRY],
    work_sources: [
      {
        slug: COMMON_SOURCE,
        provider: 'github',
        locator: `${COMMON_OWNER}/${COMMON_REPOSITORY}`,
        forge: FIXTURE_FORGE,
        credential: FIXTURE_CREDENTIAL,
      },
    ],
    repositories: [
      {
        slug: COMMON_REPOSITORY,
        forge: FIXTURE_FORGE,
        owner: COMMON_OWNER,
        repo: COMMON_REPOSITORY,
        base_branch: 'main',
        credential: FIXTURE_CREDENTIAL,
      },
    ],
    projects: [{ slug: 'default', name: 'Default', repositories: [COMMON_REPOSITORY], sources: [COMMON_SOURCE] }],
  });
  return tenant.tenant_id;
}
