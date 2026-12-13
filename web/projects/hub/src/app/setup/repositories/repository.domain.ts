import { type Open, openWord, readWholeNumber } from 'fleet/core';

/** The landing policies this build knows, in the hub's declared order. */
export const KNOWN_LANDING_POLICIES = ['merge-on-checks', 'fast-forward', 'park'] as const;

/** A landing policy this build can name. */
export type KnownLandingPolicy = (typeof KNOWN_LANDING_POLICIES)[number];

/** A repository's landing policy: an open vocabulary (`bzh:frontend-open-vocabulary`); one this build does not list is
 * kept raw so it reads and round-trips unchanged. */
export type LandingPolicy = Open<KnownLandingPolicy>;

/** When a repository check runs. */
export type CheckPolicy = Open<'always' | 'changed'>;

/** One effective check in the repository overview. */
export interface RepositoryCheck {
  readonly slug: string;
  readonly command: string;
  readonly policy: CheckPolicy;
}

/** The forge a repository lands through. */
export interface RepositoryForgeRef {
  readonly id: string;
  readonly slug: string;
  readonly name: string;
}

/** The credential a repository acts with. */
export interface RepositoryCredentialRef {
  readonly id: string;
  readonly slug: string;
}

/** A repository, as the board reads it. */
export interface Repository {
  readonly id: string;
  /** The handle people type; it may be renamed. */
  readonly slug: string;
  /** The display label; it takes the slug when none is given. */
  readonly name: string;
  readonly forge: RepositoryForgeRef;
  readonly credential: RepositoryCredentialRef;
  readonly owner: string;
  readonly repo: string;
  readonly baseBranch: string;
  readonly landingPolicy: LandingPolicy;
  readonly allowNoCi: boolean;
  /** Hours a parked change waits; `null` when the hub's default applies. */
  readonly parkTimeoutHours: number | null;
  /** Seconds an empty-but-successful check read waits before escalating; `null` when the hub's default applies. */
  readonly noCiGraceSeconds: number | null;
  readonly retired: boolean;
  readonly revision: number;
  readonly createdBy: string;
  readonly createdByName: string | null;
}

/** Whether a forge can honour a landing policy, and what it lacks when it cannot. */
export interface LandingPolicyHonour {
  readonly policy: LandingPolicy;
  readonly honoured: boolean;
  readonly missing: readonly string[];
}

/** Whether `policy` parks — the only policy a park timeout applies to. */
export function parks(policy: LandingPolicy): boolean {
  return policy === 'park';
}

/** Whether a repository's name only repeats its slug. */
export function nameRepeatsSlug(repository: Repository): boolean {
  return repository.name === repository.slug;
}

/** The honour entry for `policy` in `honour`, or `undefined` when the forge's honour list does not name it. */
export function honourFor(
  honour: readonly LandingPolicyHonour[],
  policy: LandingPolicy,
): LandingPolicyHonour | undefined {
  const key = openWord(policy);
  return honour.find((entry) => openWord(entry.policy) === key);
}

/** What the repository form edits: text as typed, choices by id or key. */
export interface RepositoryDraft {
  readonly slug: string;
  readonly name: string;
  /** A forge id; required here though optional on the wire. */
  readonly forge: string;
  readonly owner: string;
  readonly repo: string;
  readonly baseBranch: string;
  /** A credential id of the chosen forge. */
  readonly credential: string;
  /** A landing-policy key; blank omits it on create, and a stored unknown key is kept as it is. */
  readonly landingPolicy: string;
  readonly allowNoCi: boolean;
  /** Whether the hub's default park timeout is chosen — an explicit choice, never a blank hours field. */
  readonly parkTimeoutDefault: boolean;
  /** Hours as typed; judged only while the policy parks and the default is not chosen. */
  readonly parkTimeoutHours: string;
  /** Whether the hub's default no-CI grace is chosen — an explicit choice, never a blank seconds field. */
  readonly noCiGraceDefault: boolean;
  /** Seconds as typed; judged only while the default is not chosen. */
  readonly noCiGraceSeconds: string;
}

/** A new repository's starting draft: nothing chosen but the default park timeout and no-CI grace. */
export const EMPTY_REPOSITORY_DRAFT: RepositoryDraft = {
  slug: '',
  name: '',
  forge: '',
  owner: '',
  repo: '',
  baseBranch: '',
  credential: '',
  landingPolicy: '',
  allowNoCi: false,
  parkTimeoutDefault: true,
  parkTimeoutHours: '',
  noCiGraceDefault: true,
  noCiGraceSeconds: '',
};

/** What a stated park timeout that is not one says. */
export const PARK_TIMEOUT_MESSAGE = 'Enter whole hours from 1, or choose the default';

/** A stated park timeout's hours, or `null` when the text is not a whole number of at least one hour — the hub's
 * own bound. Blank, malformed, unsafe, and overflowing text are all `null`, never a default. */
export function readParkTimeoutHours(text: string): number | null {
  const hours = readWholeNumber(text);
  return hours !== null && hours >= 1 ? hours : null;
}

/** What a stated no-CI grace that is not one says. */
export const NO_CI_GRACE_MESSAGE = 'Enter whole seconds from 1 to 2147483647, or choose the default';

/** The hub's longest no-CI grace. */
const MAX_NO_CI_GRACE_SECONDS = 2 ** 31 - 1;

/** A stated no-CI grace's seconds, or `null` when the text is not a whole number of seconds within
 * the hub's own bounds. Blank, malformed, unsafe, and overflowing text are all `null`, never a default. */
export function readNoCiGraceSeconds(text: string): number | null {
  const seconds = readWholeNumber(text);
  return seconds !== null && seconds >= 1 && seconds <= MAX_NO_CI_GRACE_SECONDS ? seconds : null;
}

/** Whether a draft's park timeout is judged and sent: only while its policy parks. */
export function draftParks(draft: Pick<RepositoryDraft, 'landingPolicy'>): boolean {
  return draft.landingPolicy === 'park';
}

/** The record kind the hub's change log files a repository under. */
export const REPOSITORY_RECORD_KIND = 'repository';
