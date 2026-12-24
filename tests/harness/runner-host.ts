import { spawnSync } from 'node:child_process';
import * as crypto from 'node:crypto';
import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import type { APIRequestContext, TestInfo } from '@playwright/test';
import { parse, stringify } from 'smol-toml';
import { type CliResult, runCommand } from './cli';
import { clockEnv, ClockStack, type Membership, RANK } from './clock-stack';
import { hostClock } from './client/clock';
import { type HostSocketClient, hostSocketApi, type RunnerClient, type RunnerHostClient, runnerHostApi, type TickPass } from './client/runner';
import type { Ledger } from './client/ledger';
import { type LiveDaemon, isAlive, killLive, logTail, stopDaemon, stopLive } from './daemons/process';
import { startRunnerHost } from './daemons/runner-host';
import { BLIZZARD_ROOT, binDir, daemonEnv, mockBinDir, pinnedNames, readContract, requireBinary } from './env';
import { HOST_CONFIG_FILE, hasConfigFile, hostConfigFile, writableHostConfigFile } from './config-file';
import { runnerStoreTemplate, RUNNER_STORE } from './init-templates';
import { scanLog } from './logs';
import { checkOwnedKeys, checkProfile, expandProfile, mergeHostProfile, parseProfile, type TomlTable } from './profiles';
import { type OtlpSink, startOtlpSink } from './otlp-sink';
import { type OriginReads, originReads } from './runner-git';
import type { VendorUsage } from './vendor-usage';

/** The Linux `sockaddr_un` bound the host's `host.sock` must fit, terminator excluded. */
export const SOCKET_PATH_LIMIT = 107;
/** The variable that arms the mock harness; the host's workers must carry it, and no `runnerEnv` may take it away. */
export const FENCE_VAR = 'BLIZZARD_MOCK_HARNESS_FENCE';
const TRACE_SEND_CAP_VAR = 'BLIZZARD_TRACE_SEND_CAP_MS';
/**
 * A worker CLI abandons its span send after a short cap, which a loaded test machine overruns, losing the span a test
 * then waits for. The host carries this wider one for its workers.
 */
const TRACE_SEND_CAP_MS = '5000';
/** What a mock worker is passed beyond the runner's own allowlist. */
export const WORKER_ENV_PASSTHROUGH = [FENCE_VAR, 'WR_TRANSCRIPTS_ROOT', TRACE_SEND_CAP_VAR];
const FENCE_FILE = '.blizzard-mock-harness-fence';
const PLACEHOLDERS = ['workspace', 'origins', 'forgeOrigins', 'mockBin', 'mockOpencode2', 'opencode', 'usageBase', 'bundle', 'stubs'];
const SERVICE_BINARY = 'winter-fleet';
/** The runner's former command: it holds every runner command, the ones a running host answers included. */
const RUNNER_BINARY = 'blizzard-runner';
const FIRST_RUNNER = 'runner-local';

/** Whether any string anywhere in `value` names the `${name}` placeholder. */
function namesPlaceholder(value: unknown, name: string): boolean {
  if (typeof value === 'string') return value.includes(`\${${name}}`);
  if (Array.isArray(value)) return value.some((item) => namesPlaceholder(item, name));
  if (value !== null && typeof value === 'object') return Object.values(value).some((item) => namesPlaceholder(item, name));
  return false;
}

/**
 * The engine-backed `mock-opencode-2`, emitted once into `dir` as an `opencode` binary a profile names as
 * `${mockOpencode2}`: a managed service answering like OpenCode 2, each turn's prompt run as a fenced script.
 */
async function emitMockOpencode2(dir: string, levers: string[], run: (command: string, args: string[], home: string) => Promise<unknown>, home: string, version?: string): Promise<string> {
  const binary = path.join(dir, 'opencode');
  fs.mkdirSync(dir, { recursive: true });
  const versioned = version === undefined ? [] : ['--version', version];
  await run(requireBinary(mockBinDir(), 'mock-opencode-2'), ['emit-engine', '--out', binary, ...versioned, ...levers.flatMap((lever) => ['--lever', lever])], home);
  return binary;
}

/** What `${opencode}` holds: `1` is OpenCode 1, as `mock-opencode`; a version is the engine-backed `mock-opencode-2` reporting it. */
export type OpencodeRelease = 1 | `${number}.${number}.${number}`;

/** What a test hands a host: the options of the runner-world and hub-world fixtures, one set per host. */
export interface RunnerHostOptions {
  /** Inline host-file overlay; merged over `runner.toml` beside the spec. */
  runnerConfig: TomlTable;
  /** Environment for the host process, over the isolated defaults. */
  runnerEnv: Record<string, string>;
  runnerLoop: 'stepped' | 'timed';
  /** `false` initializes the host and leaves it unstarted; `restart()` is then its first boot. */
  runnerStarted: boolean;
  /** Points the `anthropic` subscription at a minted credential and the counterpart, sampling on every host pass. */
  runnerSampling: boolean;
  /** `false` declares no subscription at all, so the host's runner names none and its panel lists none. */
  runnerSubscribed: boolean;
  /**
   * Starts a sink the host exports its traces to: the host's `OTEL_EXPORTER_OTLP_ENDPOINT` names it, and it is the
   * handle's `otlp`. Whether the host traces at all stays a `runner.toml` or `runnerConfig` setting. `'hung'` starts a
   * sink that accepts each connection and never answers.
   */
  runnerOtlp: boolean | 'hung';
  /** Export to a sink owned by the test rather than creating a host-owned sink. */
  runnerTraceEndpoint: string | undefined;
  /**
   * Files of a harness bundle, by path under the bundle directory (`opencode/opencode.json`), written into a test-owned
   * directory before the host boots. A profile names the directory as `${bundle}`, as in `harness.config_dir`.
   */
  runnerBundle: Record<string, string>;
  /** The failure levers the `${mockOpencode2}` service, and every OpenCode 2 `${opencode}` installs, is emitted with, by name (`NEVER_REGISTERED`). */
  runnerOpencode2Levers: string[];
  /**
   * The release installed at `${opencode}` when the host is built: a host-owned `opencode` path a profile names as
   * `runner[].opencode.binary`, which `installOpencode()` later replaces in place.
   */
  runnerOpencode: OpencodeRelease;
  /**
   * Executable scripts by file name, written into a test-owned directory before the host boots; a profile names the
   * directory as `${stubs}`, as in `runner[].worker.path_prepend`. A script, and a `runnerBundle` file, names the
   * host's log directory as `${logs}`; `workerLog` reads what was appended there.
   */
  runnerStubs: Record<string, string>;
  /**
   * Prices OpenCode models for the host: per-token rates by `provider` then `model`, written as the `opencode/models.json`
   * of a test-owned cache home the host's `XDG_CACHE_HOME` names. A `runnerEnv` naming `XDG_CACHE_HOME` wins.
   */
  runnerModelPrices: Record<string, Record<string, { input: number; output: number; cache_read: number; cache_write: number }>>;
  /**
   * Prices OpenCode 2 models for the host: per-million-token rates by `provider` then `model`, written as the
   * `models-dev:v2:catalog` row of the `kv` table in `opencode/opencode.db` under a test-owned data home the host's
   * `XDG_DATA_HOME` names. A `runnerEnv` naming `XDG_DATA_HOME` wins, and the row goes there.
   */
  runnerModelCatalog: Record<string, Record<string, { input: number; output: number; cache_read: number; cache_write: number }>>;
  /**
   * Puts a `winter` that records its invocation and exits 99 first on the host's `PATH`, over the ambient one, so a host
   * that reaches for the workspace tool is caught; the handle's `winterInvoked()` reports it. `winter runner`, which every
   * worker's hooks run, passes through. A `runnerEnv.PATH` beside it is refused.
   */
  runnerWinterTrap: boolean;
  /**
   * Lays the host out as an adopted runner: the runner `name` the operator already minted at the hub (`runnerId` and
   * its `token`) on a host scaffolded but never registered, so the hub lists no host for it. The ids and token go
   * into the documented host files through `prepareStopped`. Needs `runnerStarted: false`: the host's first boot is
   * the runner's own registration.
   */
  runnerAdopted: { name: string; runnerId: string; token: string } | undefined;
  /**
   * A directory the test already initialized, which the host boots over instead of one the fixture creates: enrollment
   * and `add` are skipped, local runtime files are reconciled when the profile selects harnesses, runners are read from its
   * host file and tokens from its `.env` and store, and the directory is left to its owner when the host is disposed.
   */
  runnerDir: string | undefined;
  /** Forge-backed bare origins supplied by repositories the test owns, replacing the fixture's same-named origins. */
  runnerRepositories: Record<string, string>;
  /** `true` runs `init` against an empty directory instead of seeding `data/host.db` from the per-run store template. */
  coldInit: boolean;
}

export const DEFAULT_RUNNER_OPTIONS: RunnerHostOptions = {
  runnerConfig: {},
  runnerEnv: {},
  runnerLoop: 'stepped',
  runnerStarted: true,
  runnerSampling: false,
  runnerSubscribed: true,
  runnerOtlp: false,
  runnerTraceEndpoint: undefined,
  runnerBundle: {},
  runnerOpencode2Levers: [],
  runnerOpencode: 1,
  runnerStubs: {},
  runnerModelPrices: {},
  runnerModelCatalog: {},
  runnerWinterTrap: false,
  runnerAdopted: undefined,
  runnerDir: undefined,
  runnerRepositories: {},
  coldInit: false,
};

/** A test-owned runner host: a real `winter-fleet runner host` built only through the CLI and the documented files. */
export interface RunnerHost extends OriginReads {
  /** The host directory. */
  readonly dir: string;
  /** Minted fixture workspace; its basic provider creates one environment named for each chunk. */
  readonly workspace: string;
  readonly url: string;
  /** The host's Unix socket, `<dir>/host.sock`. */
  readonly socket: string;
  /** The host's private home: the config, data and credential directories its process sees. */
  readonly home: string;
  /** Host file immediately after init, before fixture overlays. */
  readonly initHostFile: string;
  /** Current host file bytes, encoded as UTF-8. */
  hostFile(): string;
  /** Its runners by name, each a client at the host's URL under the id enrollment gave. */
  readonly runners: Record<string, RunnerClient & { id: string; name: string }>;
  readonly api: RunnerHostClient;
  /** The same host routes over `host.sock`, with the step routes. */
  readonly socketApi: HostSocketClient;
  /** The pid of the host process now running, or last run; `undefined` before a first boot. */
  readonly pid: number | undefined;
  readonly logPath: string;
  /** The sink the host exports to, when `runnerOtlp` asked for one; it is closed when the host is disposed. */
  readonly otlp: OtlpSink | undefined;
  /**
   * Where the host reads its workers' transcripts: the default runner's `transcripts_root`, which the host process
   * carries as `WR_TRANSCRIPTS_ROOT` for the workers it spawns. Read from the host file at each boot.
   */
  readonly transcriptsRoot: string;
  logTail(): string;
  /** The whole host log, across restarts. */
  log(): string;
  /**
   * The host's hub tokens: its host token from `.env`, and each runner's sealed in the store under its id, opened
   * under the host's key — what `init` sealed, or a later `runner token set`.
   */
  hubTokens(): HostHubTokens;
  /**
   * Empties the stopped host's `.env` and deletes every runner's sealed token from its store, as a host no hub added
   * holds no token. Throws when the host is running.
   */
  clearHubTokens(): void;
  /**
   * The operator's rename on the stopped host: the runner `from` is named `to` in the host file. The store holds its
   * token under its id, so the handle's `runners` and `hubTokens()` follow the new name, under the same id. Throws when
   * the host is running, or names no runner `from` or one already named `to`.
   */
  renameRunner(from: string, to: string): void;
  /** Deletes the stopped host's store, `data/host.db` and its sidecars; the next boot builds it anew. Throws when the host is running. */
  removeStore(): void;
  /**
   * The headers a worker of lease `leaseId` calls the runner with: the lease token the runner exported to it, as the
   * mock harness recorded at spawn, as a bearer or, with `'lease-token'`, in `X-Blizzard-Lease-Token` as the worker's
   * exporter sends it. Throws when no spawned session recorded that lease.
   */
  workerHeaders(leaseId: string, form?: 'bearer' | 'lease-token'): Record<string, string>;
  /** The lease token the runner exported to the worker of lease `leaseId`, as the mock harness recorded it at spawn; for a scan that no secret leaves. Throws when no spawned session recorded that lease. */
  leaseToken(leaseId: string): string;
  /** The installed `blizzard` CLI, by absolute path: a worker's own `PATH` need not hold it, as under `npx playwright test`. */
  readonly cliBinary: string;
  /**
   * Edits live host and runner settings through the API on a running host, or boot configuration in the stopped host's
   * file; before the first boot, the file seeds both.
   */
  reconfigure(overlay: TomlTable): Promise<void>;
  /** Removes the transcripts root, as an operator's rotation does. */
  rotateTranscripts(): void;
  /**
   * Runs the real `blizzard-runner` on this host's directory, under the host's isolated environment. A non-zero exit is
   * the result, not an error.
   */
  cli(args: string[]): Promise<CliResult>;
  /**
   * Runs `command` verbatim in a shell, as a person pasting it would, under the host's isolated environment, with `input`
   * on its stdin. A non-zero exit is the result, not an error.
   */
  shell(command: string, input?: string): Promise<CliResult>;
  /**
   * Change documented host files only while stopped; tokens must have been minted by enrollment, not this seam. A
   * runner's token is sealed through the stopped host's `runner token set`, after its id is written.
   */
  prepareStopped(layout: { hostToken?: string; runnerTokens?: Record<string, string>; runnerSubscriptions?: Record<string, string>; runnerIds?: Record<string, string> }): void;
  /** Whether the winter trap has been run since the host was built; `false` on a host built without `runnerWinterTrap`. */
  winterInvoked(): boolean;
  /** Basic-provider layout observations for a chunk and repository in this workspace. */
  workspaceLayout(chunk: string, repo: string): { landed: boolean; project: boolean; winter: boolean };
  /** The commit a branch of the minted world's bare origin `repo` points at, or `undefined` when the branch is not there. */
  originHead(repo: string, branch: string): Promise<string | undefined>;
  /** The session records the mock harness kept in the minted workspace, each parsed, in file-name order. */
  mockSessions(): Promise<MockSessionRecord[]>;
  /** What a stub or a bundle hook appended to the log `name` under the host's `${logs}`, or `undefined` before it wrote any. */
  workerLog(name: string): string | undefined;
  /** The session documents `mock-opencode` exported under the host's own transcripts root, each parsed, in file-name order. */
  opencodeExports(): Promise<OpencodeExport[]>;
  /** One pass of a runner, answered once it has completed; with no name, the sole runner's. */
  step(runner?: string): Promise<TickPass>;
  /** One pass of the host's own sweeps. */
  stepHost(): Promise<TickPass>;
  /** `SIGTERM` to the host's process group, `SIGKILL` after the grace. */
  stop(): Promise<number | string>;
  /** `SIGKILL` to the host's process group. */
  kill(): Promise<void>;
  /** Stops a live host, then boots the same directory on the same port. On an unstarted host, the first boot. */
  restart(): Promise<void>;
  /**
   * Replaces the `opencode` at `${opencode}` with `release` in one rename, as an operator's upgrade replaces it in place,
   * whether the host is running or stopped. A service an OpenCode 2 release registered is stopped first, as an upgrade
   * restarts it; the runner starts the new release's when it next needs one.
   */
  installOpencode(release: OpencodeRelease): Promise<void>;
}

/** One session the mock harness recorded: its invocations in order. The mock owns the rest of the shape. */
export interface MockSessionRecord {
  invocations: { kind: string }[];
  [key: string]: unknown;
}

/** One `mock-opencode` session export: the session's info and its messages' parts. */
export interface OpencodeExport {
  info: { id: string; parentID?: string | null; [key: string]: unknown };
  messages: { info: { role: string; [key: string]: unknown }; parts: { type: string; tool?: string; cost?: number; tokens?: { input: number }; [key: string]: unknown }[] }[];
}

/** Where a host enrolls: the hub, a tenant on it, and an operator session when the hub offers an IdP. */
export interface HubBinding {
  url: string;
  tenantId?: string;
  /** A config home holding a logged-in operator's session, for `init`; the host process keeps its own. */
  operatorHome?: () => Promise<string>;
  /** The directory the hub's forge keeps its bare repositories in, which a host's `${forgeOrigins}` expands to. */
  forgeOrigins?: string;
}

export interface BuilderContext {
  hub: HubBinding;
  context: APIRequestContext;
  ledger: Ledger;
  testInfo: TestInfo;
  vendor: VendorUsage;
  /** The stack the world's clock is: on a controlled one, each host starts on the controlled clock and joins it. System when absent. */
  clock?: ClockStack;
  /** Where each host's scratch root is made; the harness check alone overrides it. */
  scratchRoot?: string;
  /** Where host runtime directories are made; the harness check alone overrides it. */
  runtimeRoot?: string;
}

export interface RunnerHostBuilder {
  create(options?: Partial<RunnerHostOptions>): Promise<RunnerHost>;
  /** Stops every host the builder made and removes their scratch roots; throws on a statement-guard refusal in a host log. */
  disposeAll(): Promise<void>;
}

/** A host's hub tokens: its own from `.env`, and each runner's sealed in its store, by runner name. */
export interface HostHubTokens {
  host: string | undefined;
  runners: Record<string, string | undefined>;
}

interface EnvVariable {
  name: string;
  name_rule: { prefix: string; replace_pattern: string; replacement: string; upper_case: boolean } | null;
  deprecated: boolean;
}

/** The `env` section of `contracts/config/host.json`: the file and the variables enrollment writes there. */
function hostEnvContract(): { file: string; variables: EnvVariable[] } {
  const document = JSON.parse(fs.readFileSync(path.join(BLIZZARD_ROOT, 'contracts', 'config', 'host.json'), 'utf8')) as {
    env: { file: string; variables: EnvVariable[] };
  };
  return document.env;
}

/** The `.env` assignments, as the runner reads them: comments skipped, one pair of quotes stripped, the last wins. */
export function parseDotenv(text: string): Record<string, string> {
  const assigned: Record<string, string> = {};
  for (const line of text.split('\n')) {
    const stripped = line.trim();
    if (stripped === '' || stripped.startsWith('#') || stripped.startsWith(';') || !stripped.includes('=')) continue;
    const at = stripped.indexOf('=');
    let value = stripped.slice(at + 1).trim();
    if (value.length >= 2 && (value[0] === '"' || value[0] === "'") && value.at(-1) === value[0]) value = value.slice(1, -1);
    assigned[stripped.slice(0, at).trim()] = value;
  }
  return assigned;
}

/** The host token `.env` holds, under the contract's one fixed variable that is not deprecated. */
export function readHostToken(dir: string): string | undefined {
  const contract = hostEnvContract();
  const file = path.join(dir, contract.file);
  const assigned = fs.existsSync(file) ? parseDotenv(fs.readFileSync(file, 'utf8')) : {};
  const fixed = contract.variables.find((variable) => variable.name_rule === null && !variable.deprecated);
  if (fixed === undefined) throw new Error(`contracts/config/host.json declares no host token variable: ${JSON.stringify(contract)}`);
  return assigned[fixed.name];
}

/** Each runner's hub token the host at `dir` holds sealed, by runner name, opened under the key `env` resolves. */
function readSealedRunnerTokens(dir: string, env: NodeJS.ProcessEnv): Record<string, string | undefined> {
  const script = path.join(BLIZZARD_ROOT, 'tests', 'support', 'read_runner_hub_tokens.py');
  const read = spawnSync(requireBinary(binDir(), 'python'), [script, dir], { env, encoding: 'utf8' });
  if (read.status !== 0) throw new Error(`reading the sealed runner tokens of ${dir} exited ${read.status}:\n${read.stdout}${read.stderr}`);
  const held = JSON.parse(read.stdout) as Record<string, string | null>;
  return Object.fromEntries(Object.entries(held).map(([name, token]) => [name, token ?? undefined]));
}

/** The contract's path entries, for the file a handle edit touches. */
function hostPath(dir: string, contractPath: string): string {
  const document = JSON.parse(fs.readFileSync(path.join(BLIZZARD_ROOT, 'contracts', 'config', 'host.json'), 'utf8')) as { paths: { path: string }[] };
  if (!document.paths.some((entry) => entry.path === contractPath)) throw new Error(`contracts/config/host.json declares no path ${contractPath}`);
  return path.join(dir, ...contractPath.split('/'));
}

/** The lease credential the mock harness recorded for the session spawned under `leaseId`, scanning `stateDir`. */
export function recordedLeaseToken(stateDir: string, leaseId: string): string {
  const files = fs.existsSync(stateDir) ? fs.readdirSync(stateDir).filter((name) => name.endsWith('.json')) : [];
  for (const name of files) {
    const state = JSON.parse(fs.readFileSync(path.join(stateDir, name), 'utf8')) as { spawn_credential?: { lease_id: string | null; lease_token: string | null } | null };
    const credential = state.spawn_credential;
    if (credential?.lease_id === leaseId && credential.lease_token != null) return credential.lease_token;
  }
  throw new Error(`no mock session under ${stateDir} recorded a spawn credential for lease ${leaseId} (${files.length} sessions read)`);
}

/** `runnerEnv` names the contract pins, or the fence, are refused: they hold the host in its fenced world. */
export function checkRunnerEnv(runnerEnv: Record<string, string>, pinned: string[] = pinnedNames()): string[] {
  return Object.keys(runnerEnv).flatMap((name) => {
    if (pinned.includes(name)) return [`runnerEnv ${name}: the environment contract (daemon-env.json) sets it, so a test cannot change it`];
    if (name === FENCE_VAR) return [`runnerEnv ${name}: the fixture sets it, so a test cannot change it`];
    if (name === 'BLIZZARD_CLOCK') return [`runnerEnv ${name}: the fixture sets it from clockMode, so a test cannot change it`];
    return [];
  });
}

/** The host profile as the spec states it: `runner.toml` beside the spec, with the inline config merged over it. */
export function profileFor(specFile: string, inline: TomlTable): TomlTable {
  const file = path.join(path.dirname(specFile), 'runner.toml');
  const fromFile = fs.existsSync(file) ? parseProfile(fs.readFileSync(file, 'utf8')) : {};
  return mergeHostProfile(fromFile, inline);
}

/** Every problem in a host profile and its env; nothing has started when this is asked. */
export function checkHostOptions(profile: TomlTable, runnerEnv: Record<string, string>, winterTrap = false): string[] {
  const problems = [...checkProfile(profile, { contract: 'host', placeholders: PLACEHOLDERS }), ...checkOwnedKeys(profile), ...checkRunnerEnv(runnerEnv)];
  if (winterTrap && 'PATH' in runnerEnv) problems.push('runnerEnv PATH: runnerWinterTrap puts the trap first on PATH, so a test cannot also set it');
  return problems;
}

/** The refusal for a socket path over the limit, naming the path and its length; `undefined` when it fits. */
export function socketPathProblem(socket: string): string | undefined {
  const length = Buffer.byteLength(socket);
  return length <= SOCKET_PATH_LIMIT
    ? undefined
    : `the host socket ${socket} is ${length} bytes, over the ${SOCKET_PATH_LIMIT}-byte limit a Unix socket path takes; use a shorter scratch root`;
}

function readHostFile(dir: string): TomlTable {
  return parse(fs.readFileSync(hostConfigFile(dir), 'utf8')) as TomlTable;
}

function runnerEntries(file: TomlTable): { name: string; id: string }[] {
  return ((file.runner ?? []) as TomlTable[]).map((entry) => ({ name: entry.name as string, id: entry.id as string }));
}

interface Timings {
  mintMs: number;
  initMs: number;
  addMs: number;
  bootMs: number;
}

export function runnerHostBuilder(given: BuilderContext): RunnerHostBuilder {
  const ctx = { ...given, clock: given.clock ?? new ClockStack('system') };
  const { testInfo } = ctx;
  const made: { dispose: (failed: boolean) => Promise<string[]> }[] = [];
  let count = 0;

  const create = async (given: Partial<RunnerHostOptions> = {}): Promise<RunnerHost> => {
    let options: RunnerHostOptions = { ...DEFAULT_RUNNER_OPTIONS, ...given };
    if (options.runnerTraceEndpoint !== undefined && options.runnerOtlp !== false) throw new Error('runnerTraceEndpoint and runnerOtlp cannot both be set');
    if (ctx.clock.controlled && options.runnerLoop === 'timed') {
      throw new Error('runnerLoop "timed" runs the host\'s passes on a timer, and clockMode "controlled" pairs only with stepped daemons. Use runnerLoop "stepped", or declare clockMode "system".');
    }
    const profile = profileFor(testInfo.file, options.runnerConfig);
    const problems = checkHostOptions(profile, options.runnerEnv, options.runnerWinterTrap);
    if (problems.length > 0) throw new Error(`the runner host options are unsound:\n${problems.join('\n')}`);

    const adopted = options.runnerAdopted;
    if (adopted !== undefined && options.runnerStarted) throw new Error('runnerAdopted needs runnerStarted: false; the first boot is the adopted runner registering');
    const index = count++;
    // A hub holds one live host per name and a host is named for its first runner, so a test's later hosts each name theirs.
    const ownDir = options.runnerDir;
    if (ownDir !== undefined && adopted !== undefined) throw new Error('runnerDir and runnerAdopted cannot both be set');
    let defaultRunner = adopted?.name ?? (index === 0 ? FIRST_RUNNER : `${FIRST_RUNNER}-${index}`);
    const root = path.join(ctx.scratchRoot ?? os.tmpdir(), `bzh-${crypto.randomBytes(4).toString('hex')}`);
    const runtimeRoot = ctx.runtimeRoot ?? process.env.BLIZZARD_TEST_HOST_RUNTIME;
    const dir = ownDir ?? (runtimeRoot ? path.join(runtimeRoot, path.basename(root)) : path.join(root, 'h'));
    const socket = path.join(dir, 'host.sock');
    const tooLong = socketPathProblem(socket);
    if (tooLong !== undefined) throw new Error(tooLong);

    const home = path.join(root, 'home');
    const logPath = testInfo.outputPath(`runner-host-${index}.log`);
    const timings: Timings = { mintMs: 0, initMs: 0, addMs: 0, bootMs: 0 };
    let daemon: LiveDaemon | undefined;
    let disposed = false;
    let ownsRuntime = false;
    let otlp: OtlpSink | undefined;
    // The emitted OpenCode 2 service, stopped with the host: it detaches from whatever started it.
    let opencode2: { binary: string; env: NodeJS.ProcessEnv } | undefined;
    let membership: Membership | undefined;
    const leaveClock = (): void => {
      membership?.leave();
      membership = undefined;
    };

    const dispose = async (failed: boolean): Promise<string[]> => {
      if (disposed) return [];
      disposed = true;
      leaveClock();
      if (daemon !== undefined) await stopDaemon(daemon);
      if (opencode2 !== undefined) await runCommand(opencode2.binary, ['service', 'stop'], { env: opencode2.env, cwd: root });
      await otlp?.close();
      const refusals = scanLog(logPath).map((line) => line.raw);
      if (failed && fs.existsSync(logPath)) await testInfo.attach(`runner host ${index} log`, { body: logTail(logPath), contentType: 'text/plain' });
      await testInfo.attach(`runner host ${index} timings`, { body: JSON.stringify(timings), contentType: 'application/json' });
      fs.rmSync(root, { recursive: true, force: true });
      if (ownsRuntime) fs.rmSync(dir, { recursive: true, force: true });
      return refusals;
    };
    made.push({ dispose });

    try {
      if (ownDir === undefined && runtimeRoot) {
        fs.mkdirSync(dir, { mode: 0o700 });
        ownsRuntime = true;
      }
      fs.mkdirSync(home, { recursive: true });
      const bundle = path.join(root, 'bundle');
      const stubs = path.join(root, 'stubs');
      const logs = path.join(root, 'logs');
      fs.mkdirSync(logs, { recursive: true });
      const placed = (content: string): string => content.replaceAll('${logs}', logs);
      for (const [file, content] of Object.entries(options.runnerBundle)) {
        const target = path.join(bundle, file);
        if (!path.resolve(target).startsWith(`${bundle}${path.sep}`)) throw new Error(`runnerBundle ${file}: a bundle file lies under the bundle directory`);
        fs.mkdirSync(path.dirname(target), { recursive: true });
        fs.writeFileSync(target, placed(content));
      }
      for (const [file, content] of Object.entries(options.runnerStubs)) {
        const target = path.join(stubs, file);
        if (!path.resolve(target).startsWith(`${stubs}${path.sep}`)) throw new Error(`runnerStubs ${file}: a stub lies under the stubs directory`);
        fs.mkdirSync(path.dirname(target), { recursive: true });
        fs.writeFileSync(target, placed(content), { mode: 0o755 });
      }
      const transcripts = path.join(root, 'transcripts');
      if (options.runnerOtlp !== false) otlp = await startOtlpSink({ hang: options.runnerOtlp === 'hung' });
      const priced = Object.entries(options.runnerModelPrices);
      if (priced.length > 0) {
        const cache = path.join(root, 'priced-cache');
        fs.mkdirSync(path.join(cache, 'opencode'), { recursive: true });
        const models = Object.fromEntries(priced.map(([provider, rates]) => [provider, { models: Object.fromEntries(Object.entries(rates).map(([model, cost]) => [model, { cost }])) }]));
        fs.writeFileSync(path.join(cache, 'opencode', 'models.json'), JSON.stringify(models));
        options = { ...options, runnerEnv: { XDG_CACHE_HOME: cache, ...options.runnerEnv } };
      }
      const cataloged = Object.entries(options.runnerModelCatalog);
      if (cataloged.length > 0) {
        const data = options.runnerEnv.XDG_DATA_HOME ?? path.join(home, '.local', 'share');
        fs.mkdirSync(path.join(data, 'opencode'), { recursive: true });
        const catalog = Object.fromEntries(
          cataloged.map(([provider, rates]) => [
            provider,
            { models: Object.fromEntries(Object.entries(rates).map(([model, rate]) => [model, { cost: { text: { input: { price: rate.input, cache: { read: rate.cache_read, write: rate.cache_write } }, output: { price: rate.output } } } }])) },
          ]),
        );
        const store = new DatabaseSync(path.join(data, 'opencode', 'opencode.db'));
        store.exec('create table if not exists kv (key text primary key, value text)');
        store.prepare('insert or replace into kv values (?, ?)').run('models-dev:v2:catalog', JSON.stringify({ updatedAt: 0, digest: 'harness', body: JSON.stringify(catalog) }));
        store.close();
      }
      const env = isolatedEnv(home, path.join(home, '.config'), options.runnerEnv);
      const trapDir = path.join(root, 'trap');
      const trapSentinel = path.join(trapDir, 'winter-invoked');
      if (options.runnerWinterTrap) {
        fs.mkdirSync(trapDir, { recursive: true });
        fs.writeFileSync(path.join(trapDir, 'winter'), `#!/bin/sh\n[ "$1" != runner ] || exec '${WORKER_BIN}/winter' "$@"\ntouch '${trapSentinel}'\nexit 99\n`, { mode: 0o755 });
        env.PATH = [trapDir, env.PATH].filter((entry) => entry !== undefined && entry !== '').join(path.delimiter);
      }
      // A CLI's sign-ins live under its state home, so the operator's config home doubles as it.
      const cliEnv = (configHome: string): NodeJS.ProcessEnv => ({ ...env, XDG_CONFIG_HOME: configHome, XDG_STATE_HOME: configHome });
      const run = async (command: string, args: string[], cliHome: string): Promise<CliResult> => {
        const result = await runCommand(command, args, { env: cliEnv(cliHome), cwd: root });
        if (result.code !== 0) throw new Error(`\`${[path.basename(command), ...args].join(' ')}\` exited ${result.code}:\n${result.stdout}${result.stderr}`);
        return result;
      };

      // The world: bare origins and a workspace, with the winter source unset so the fixture is winter-free.
      const mock = requireBinary(mockBinDir(), 'blizzard-mock-fixture');
      const scratch = path.join(root, 'world');
      let started = Date.now();
      // `mint` prints the workspace path as its last line, after any fixture log lines on the same stream.
      const minted = (await run(mock, ['mint', '--env', 'w', '--scratch-root', scratch], home)).stdout.trim().split('\n');
      const workspace = (minted[minted.length - 1] as string).trim();
      const origins = (await run(mock, ['path', '--env', 'w', '--scratch-root', scratch, '--part', 'origins'], home)).stdout.trim();
      fs.writeFileSync(path.join(workspace, FENCE_FILE), '');
      timings.mintMs = Date.now() - started;

      fs.writeFileSync(path.join(home, '.gitconfig'), '[user]\n\tname = harness\n\temail = harness@example.invalid\n');
      writeClaudeCredential(home);
      writeOpencodeCredential(home);

      const service = requireBinary(binDir(), SERVICE_BINARY);
      const runner = requireBinary(binDir(), RUNNER_BINARY);
      const operatorHome = ctx.hub.operatorHome === undefined ? path.join(home, '.config') : await ctx.hub.operatorHome();
      let initHostFile: string;
      if (ownDir === undefined) {
        started = Date.now();
        if (!options.coldInit) {
          // The store `init` would migrate, already migrated: `init` finds it at head and migrates nothing.
          const store = path.join(dir, RUNNER_STORE);
          fs.mkdirSync(path.dirname(store), { recursive: true });
          fs.copyFileSync(await runnerStoreTemplate(), store);
        }
        if (index > 0 || adopted !== undefined) {
          // `init` scaffolds the file before it reaches the hub, so a first pass against nothing leaves the scaffold to
          // rename; the second pass registers the host under that name.
          await runCommand(service, ['runner', 'init', dir, '--hub', 'http://127.0.0.1:9'], { env: cliEnv(operatorHome), cwd: root });
          if (!hasConfigFile(dir, HOST_CONFIG_FILE)) {
            throw new Error('`winter-fleet runner init` left no host file when the hub was unreachable, so the second host cannot name its runner; the scaffold-then-rename step needs revisiting');
          }
          const scaffold = readHostFile(dir);
          scaffold.hub_url = ctx.hub.url;
          (scaffold.runner as TomlTable[])[0]!.name = defaultRunner;
          fs.writeFileSync(writableHostConfigFile(dir), stringify(scaffold));
        }
        // An adopted runner's host is never registered: the scaffold above is the whole of `init`.
        if (adopted === undefined) {
          const init = await run(service, ['runner', 'init', dir, '--hub', ctx.hub.url, ...(ctx.hub.tenantId === undefined ? [] : ['--tenant', ctx.hub.tenantId])], operatorHome);
          const hostId = /\((hs_[0-9A-Z]+)\)/.exec(init.stdout + init.stderr)?.[1];
          initHostFile = fs.readFileSync(hostConfigFile(dir), 'utf8');
          if (hostId !== undefined) ctx.ledger.add('host', hostId);
          for (const entry of runnerEntries(readHostFile(dir))) ctx.ledger.add('runner', entry.id);
        } else {
          initHostFile = fs.readFileSync(hostConfigFile(dir), 'utf8');
        }
        timings.initMs = Date.now() - started;

        started = Date.now();
        // Each further runner is a `[[runner]]` of the host file, joined by `init` run again as a scaffold is — one
        // scaffold per run, each joining beside the runners the runs before it joined.
        const further = adopted === undefined ? ((profile.runner ?? []) as TomlTable[]).filter((entry) => entry.name !== defaultRunner) : [];
        for (const entry of further) {
          const file = readHostFile(dir);
          const entries = (file.runner ?? []) as TomlTable[];
          const subscription = entries[0]?.subscription;
          const projects = ((entry.projects ?? []) as TomlTable[]).map((item) => ({
            project: item.project as string,
            workspace: (item.workspace as string | undefined) ?? 'workspace-local',
          }));
          entries.push({
            name: entry.name as string,
            projects: projects.length > 0 ? projects : [{ project: 'default', workspace: 'workspace-local' }],
            // As `init`'s own scaffold runs one agent unless told otherwise.
            agents: entry.agents ?? 1n,
            ...(subscription === undefined ? {} : { subscription }),
          });
          file.runner = entries;
          fs.writeFileSync(writableHostConfigFile(dir), stringify(file));
          await run(service, ['runner', 'init', dir, '--hub', ctx.hub.url, ...(ctx.hub.tenantId === undefined ? [] : ['--tenant', ctx.hub.tenantId])], operatorHome);
          for (const joined of runnerEntries(readHostFile(dir))) ctx.ledger.add('runner', joined.id);
        }
        timings.addMs = Date.now() - started;
      } else {
        const first = runnerEntries(readHostFile(dir))[0];
        if (first === undefined) throw new Error(`runnerDir ${ownDir} holds no runner in its host file; initialize it before booting a host over it`);
        defaultRunner = first.name;
        initHostFile = fs.readFileSync(hostConfigFile(dir), 'utf8');
        for (const entry of runnerEntries(readHostFile(dir))) ctx.ledger.add('runner', entry.id);
      }

      // The overlay: the fixture's baseline first, then the profile, over the file the CLI wrote.
      const written = readHostFile(dir);
      // `init` scaffolds the `anthropic` subscription and has each runner name it; a host declaring none starts without both.
      if (!options.runnerSubscribed) {
        delete written.subscription;
        for (const entry of (written.runner ?? []) as TomlTable[]) delete entry.subscription;
      }
      const bound = options.runnerRepositories;
      const baseline: TomlTable = {
        host: '127.0.0.1',
        // The system gives the first boot its port; a restart pins the one it published.
        port: 0,
        workspace: [
          {
            id: 'workspace-local',
            root: workspace,
            provider: 'basic',
            base_branch: 'main',
            repo: fs
              .readdirSync(origins)
              .filter((name) => name.endsWith('.git'))
              .sort()
              .map((name) => ({ name: name.slice(0, -'.git'.length), url: bound[name.slice(0, -'.git'.length)] ?? `file://${path.join(origins, name)}` }))
              .concat(Object.entries(bound).filter(([name]) => !fs.existsSync(path.join(origins, `${name}.git`))).map(([name, url]) => ({ name, url }))),
          },
        ],
        subscription: options.runnerSubscribed
          ? [
              options.runnerSampling
                ? { slug: 'anthropic', usage_api_base: ctx.vendor.url, credentials_path: ctx.vendor.mintAnthropic(path.join(root, 'vendor')).path, sample_interval_seconds: 0 }
                : { slug: 'anthropic', usage_api_base: ctx.vendor.url, credentials_path: path.join(root, 'vendor', 'absent.json') },
            ]
          : [],
        runner: runnerEntries(written).map((entry) => ({
          name: entry.name,
          transcripts_root: transcripts,
          claude_code: { binary: path.join(mockBinDir(), 'mock-claude-code') },
          opencode: { enabled: false },
          worker: { env_passthrough: WORKER_ENV_PASSTHROUGH },
        })),
      };
      const mockOpencode2 = namesPlaceholder(profile, 'mockOpencode2') ? await emitMockOpencode2(path.join(root, 'opencode2'), options.runnerOpencode2Levers, run, home) : '';
      if (mockOpencode2 !== '') opencode2 = { binary: mockOpencode2, env: { ...env, [FENCE_VAR]: '1' } };
      const opencode = path.join(root, 'opencode', 'opencode');
      let releases = 0;
      const installs = namesPlaceholder(profile, 'opencode');
      const installOpencode = async (release: OpencodeRelease): Promise<void> => {
        if (!installs) throw new Error('installOpencode() needs a profile naming ${opencode} as runner[].opencode.binary');
        if (release !== 1 && release.startsWith('1.')) throw new Error(`OpenCode 1 is installed as 1, not as version ${release}`);
        fs.mkdirSync(path.dirname(opencode), { recursive: true });
        if (opencode2 !== undefined) await runCommand(opencode2.binary, ['service', 'stop'], { env: opencode2.env, cwd: root });
        let target = requireBinary(mockBinDir(), 'mock-opencode');
        if (release !== 1) {
          target = await emitMockOpencode2(path.join(root, 'opencode-releases', String(releases++)), options.runnerOpencode2Levers, run, home, release);
          // The latest engine stops whichever service is registered under the host's home when the host is disposed.
          opencode2 = { binary: target, env: { ...env, [FENCE_VAR]: '1' } };
        }
        const staged = `${opencode}.staged`;
        fs.rmSync(staged, { force: true });
        fs.symlinkSync(target, staged);
        fs.renameSync(staged, opencode);
      };
      if (installs) await installOpencode(options.runnerOpencode);
      const expanded = expandProfile(profile, { workspace, origins, forgeOrigins: ctx.hub.forgeOrigins ?? '', mockBin: mockBinDir(), mockOpencode2, opencode, usageBase: ctx.vendor.url, bundle, stubs });
      const merged = mergeHostProfile(mergeHostProfile(written, baseline), expanded);
      fs.writeFileSync(writableHostConfigFile(dir), stringify(merged));
      // A profile can select a different harness after init; reconcile locally, without another enrollment or
      // init's refresh of operator-selected runtime files.
      if (((profile.runner ?? []) as TomlTable[]).some((entry) => 'opencode' in entry || 'claude_code' in entry || 'codex' in entry)) {
        await run(requireBinary(binDir(), 'python'), [path.join(BLIZZARD_ROOT, 'tests', 'support', 'reconcile_runner_runtime.py'), dir], home);
      }

      const entries = runnerEntries(readHostFile(dir));
      /** Each runner's sealed token as last read; `undefined` once anything that may change one has run. */
      let sealedTokens: Record<string, string | undefined> | undefined;

      // The default runner's root, which the mock worker reads as `WR_TRANSCRIPTS_ROOT`; a `runnerEnv` naming it wins.
      const transcriptsRoot = (): string => {
        const file = readHostFile(dir);
        const entry = ((file.runner ?? []) as TomlTable[]).find((candidate) => candidate.name === defaultRunner);
        return options.runnerEnv.WR_TRANSCRIPTS_ROOT ?? (entry?.transcripts_root as string | undefined) ?? path.join(root, 'transcripts');
      };
      // The host and the CLI that reaches it export to the sink; the commands that build the host do not.
      const hostEnv = (): NodeJS.ProcessEnv => ({
        WR_TRANSCRIPTS_ROOT: transcriptsRoot(),
        [TRACE_SEND_CAP_VAR]: TRACE_SEND_CAP_MS,
        ...env,
        ...(otlp === undefined && options.runnerTraceEndpoint === undefined ? {} : { OTEL_EXPORTER_OTLP_ENDPOINT: otlp?.endpoint ?? options.runnerTraceEndpoint }),
      });
      const sessionsDir = options.runnerEnv.BLIZZARD_MOCK_HARNESS_STATE_DIR ?? path.join(workspace, '.blizzard-mock-harness', 'sessions');

      let url: string | undefined;
      const boot = async (): Promise<void> => {
        const begun = Date.now();
        const port = url === undefined ? undefined : Number(new URL(url).port);
        daemon = await startRunnerHost({ binary: service, dir, port, loop: options.runnerLoop, logPath, env: { ...hostEnv(), ...clockEnv(ctx.clock.controlled) } });
        url = daemon.url;
        timings.bootMs = Date.now() - begun;
        // Aligned before the call that booted it resolves; a controlled host that took no clock fails here.
        membership = await ctx.clock.join({ name: `runner host ${index}`, rank: RANK.host, client: hostClock(socket, () => logTail(logPath)) });
      };
      if (options.runnerStarted) await boot();
      const hostUrl = (): string => {
        if (url === undefined) throw new Error('the host was never started, so it has no URL yet; restart() boots it');
        return url;
      };

      const api = runnerHostApi({ context: ctx.context, testInfo, url: hostUrl, ledger: ctx.ledger, logContext: () => logTail(logPath) });
      const sock = hostSocketApi({ socket, logContext: () => logTail(logPath) });
      const runners: RunnerHost['runners'] = {};
      for (const entry of entries) runners[entry.name] = { ...api.runner(entry.id), id: entry.id, name: entry.name };

      const reads = originReads(origins, env, root, bound);
      const host: RunnerHost = {
        ...reads,
        dir,
        workspace,
        get url() {
          return hostUrl();
        },
        socket,
        home,
        initHostFile,
        hostFile: () => fs.readFileSync(hostConfigFile(dir), 'utf8'),
        runners,
        api,
        socketApi: sock,
        get pid() {
          return daemon?.pid;
        },
        logPath,
        otlp,
        get transcriptsRoot() {
          return transcriptsRoot();
        },
        logTail: () => logTail(logPath),
        log: () => (fs.existsSync(logPath) ? fs.readFileSync(logPath, 'utf8') : ''),
        hubTokens() {
          // Reading the store spawns a process, and a test asks for a token on every request it makes through a runner's
          // credentials, so the read is kept until something that can change a sealed token runs.
          sealedTokens ??= readSealedRunnerTokens(dir, hostEnv());
          const sealed = sealedTokens;
          return { host: readHostToken(dir), runners: Object.fromEntries(entries.map((entry) => [entry.name, sealed[entry.name]])) };
        },
        clearHubTokens() {
          if (daemon !== undefined && isAlive(daemon.pid)) throw new Error('the host is running; stop() it before clearHubTokens()');
          sealedTokens = undefined;
          fs.writeFileSync(path.join(dir, hostEnvContract().file), '');
          const store = new DatabaseSync(hostPath(dir, 'data/host.db'));
          try {
            store.exec('DELETE FROM runner_hub_tokens');
          } finally {
            store.close();
          }
        },
        renameRunner(from, to) {
          if (daemon !== undefined && isAlive(daemon.pid)) throw new Error('the host is running; stop() it before renameRunner()');
          const file = readHostFile(dir);
          const renamed = ((file.runner ?? []) as TomlTable[]).find((entry) => entry.name === from);
          if (renamed === undefined) throw new Error(`the host file names no runner ${from}`);
          if (entries.some((entry) => entry.name === to)) throw new Error(`the host already has a runner named ${to}`);
          renamed.name = to;
          fs.writeFileSync(writableHostConfigFile(dir), stringify(file));
          const entry = entries.find((candidate) => candidate.name === from);
          if (entry !== undefined) entry.name = to;
          const known = runners[from];
          if (known !== undefined) {
            delete runners[from];
            runners[to] = { ...known, name: to };
          }
        },
        removeStore() {
          if (daemon !== undefined && isAlive(daemon.pid)) throw new Error('the host is running; stop() it before removeStore()');
          const store = hostPath(dir, 'data/host.db');
          for (const suffix of ['', '-wal', '-shm', '-journal']) fs.rmSync(`${store}${suffix}`, { force: true });
        },
        cliBinary: requireBinary(binDir(), 'blizzard'),
        workerHeaders(leaseId, form = 'bearer'): Record<string, string> {
          const token = recordedLeaseToken(sessionsDir, leaseId);
          return form === 'bearer' ? { Authorization: `Bearer ${token}` } : { 'X-Blizzard-Lease-Token': token };
        },
        leaseToken: (leaseId) => recordedLeaseToken(sessionsDir, leaseId),
        async reconfigure(overlay) {
          const problems = [...checkProfile(overlay, { contract: 'host', placeholders: PLACEHOLDERS }), ...checkOwnedKeys(overlay)];
          if (problems.length > 0) throw new Error(`the host overlay is unsound:\n${problems.join('\n')}`);
          const placed = expandProfile(overlay, { workspace, origins, forgeOrigins: ctx.hub.forgeOrigins ?? '', mockBin: mockBinDir(), mockOpencode2, opencode, usageBase: ctx.vendor.url, bundle, stubs });
          const running = daemon !== undefined && isAlive(daemon.pid);
          const { runner: placedRunners, ...placedHost } = placed;
          if (running) {
            if (placedRunners !== undefined && !Array.isArray(placedRunners)) throw new Error('boot configuration requires stop() and restart()');
            /** The record's live keys `table` states, each whole value as JSON; anything else is boot configuration. */
            const liveEdit = (table: TomlTable, keys: Set<string>, record: string): Record<string, unknown> => {
              const set: Record<string, unknown> = {};
              const visit = (value: unknown, key: string): void => {
                if (keys.has(key)) {
                  set[key] = JSON.parse(JSON.stringify(value, (_key, v: unknown) => {
                    if (typeof v !== 'bigint') return v;
                    const number = Number(v);
                    if (!Number.isSafeInteger(number)) throw new Error(`${key}: integer cannot be represented in JSON`);
                    return number;
                  })) as unknown;
                } else if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
                  for (const [part, child] of Object.entries(value)) visit(child, key ? `${key}.${part}` : part);
                } else {
                  throw new Error(`${key}: not a live ${record} setting; boot configuration requires stop() and restart()`);
                }
              };
              for (const [key, value] of Object.entries(table)) visit(value, key);
              return set;
            };
            if (Object.keys(placedHost).length > 0) {
              const current = await api.hostSettings();
              if (!current.ok) throw new Error(`reading host settings answered ${current.status}: ${JSON.stringify(current.body)}`);
              const set = liveEdit(placedHost, new Set(current.body.settings.map((setting) => setting.key)), 'host');
              const answer = await api.writeHostSettings({ set }, current.body.revision);
              if (!answer.ok) throw new Error(`writing host settings answered ${answer.status}: ${JSON.stringify(answer.body)}`);
            }
            for (const item of (placedRunners ?? []) as TomlTable[]) {
              const { name, ...keys } = item;
              if (typeof name !== 'string' || runners[name] === undefined) throw new Error(`unknown runner ${String(name)}`);
              const client = runners[name];
              const current = await client.settings();
              if (!current.ok) throw new Error(`reading settings answered ${current.status}: ${JSON.stringify(current.body)}`);
              const set = liveEdit(keys, new Set(current.body.settings.map((setting) => setting.key)), 'runner');
              const answer = await client.writeSettings({ set }, current.body.revision);
              if (!answer.ok) throw new Error(`writing settings answered ${answer.status}: ${JSON.stringify(answer.body)}`);
            }
            return;
          }
          if (daemon !== undefined) {
            // Once booted, the store holds every live key: a file edit to one would change nothing at the next start.
            const contract = JSON.parse(fs.readFileSync(path.join(BLIZZARD_ROOT, 'contracts/config/host.json'), 'utf8')) as { keys: { path: string; lifetime: string | null }[] };
            const isLive = (key: { lifetime: string | null }): boolean => key.lifetime === 'pass' || key.lifetime === 'session';
            const containsLive = (value: unknown, key: string, live: string[]): boolean => {
              if (live.includes(key) || live.some((candidate) => candidate.startsWith(`${key}[].`))) return true;
              return value !== null && typeof value === 'object' && !Array.isArray(value)
                && Object.entries(value).some(([part, child]) => containsLive(child, key ? `${key}.${part}` : part, live));
            };
            const liveHost = contract.keys.filter((key) => !key.path.includes('[]') && isLive(key)).map((key) => key.path);
            if (Object.entries(placedHost).some(([key, value]) => containsLive(value, key, liveHost))) throw new Error('live host settings require a running host; use reconfigure() before stop()');
            const live = contract.keys.filter((key) => key.path.startsWith('runner[].') && isLive(key)).map((key) => key.path.slice('runner[].'.length));
            for (const item of Array.isArray(placedRunners) ? (placedRunners as TomlTable[]) : []) {
              if (Object.entries(item).some(([key, value]) => key !== 'name' && containsLive(value, key, live))) throw new Error('live runner settings require a running host; use reconfigure() before stop()');
            }
          }
          fs.writeFileSync(writableHostConfigFile(dir), stringify(mergeHostProfile(readHostFile(dir), placed)));
        },
        rotateTranscripts: () => fs.rmSync(transcriptsRoot(), { recursive: true, force: true }),
        cli: (args) => {
          sealedTokens = undefined;
          return runCommand(runner, args, { env: { ...hostEnv(), WR_DIR: dir }, cwd: root });
        },
        shell: (command, input) => {
          sealedTokens = undefined;
          return runCommand('sh', ['-c', command], { env: { ...hostEnv(), WR_DIR: dir }, cwd: root, input });
        },
        prepareStopped(layout) {
          sealedTokens = undefined;
          if (daemon !== undefined && isAlive(daemon.pid)) throw new Error('stop the host before changing its documented files');
          const file = readHostFile(dir);
          const configured = (file.runner ?? []) as TomlTable[];
          const names = new Set(configured.map((entry) => entry.name));
          for (const name of [
            ...Object.keys(layout.runnerSubscriptions ?? {}),
            ...Object.keys(layout.runnerIds ?? {}),
            ...Object.keys(layout.runnerTokens ?? {}),
          ]) {
            if (!names.has(name)) throw new Error(`the host has no runner ${name}`);
          }
          const tokens: Record<string, string> = {};
          if (layout.hostToken !== undefined) tokens.WR_HOST_TOKEN = layout.hostToken;
          for (const [key, token] of [...Object.entries(tokens), ...Object.entries(layout.runnerTokens ?? {})]) {
            if (/\r|\n/.test(token)) throw new Error(`token for ${key} contains a newline`);
          }
          for (const [name, subscription] of Object.entries(layout.runnerSubscriptions ?? {})) {
            configured.find((item) => item.name === name)!.subscription = subscription;
          }
          for (const [name, id] of Object.entries(layout.runnerIds ?? {})) {
            configured.find((item) => item.name === name)!.id = id;
          }
          let envText: string | undefined;
          if (Object.keys(tokens).length > 0) {
            const envFile = path.join(dir, '.env');
            envText = fs.existsSync(envFile) ? fs.readFileSync(envFile, 'utf8') : '';
            for (const [key, token] of Object.entries(tokens)) {
              envText = envText.split('\n').filter((line) => !line.startsWith(`${key}=`)).join('\n').trimEnd() + `\n${key}=${token}\n`;
            }
          }
          if (layout.runnerSubscriptions !== undefined || layout.runnerIds !== undefined) fs.writeFileSync(writableHostConfigFile(dir), stringify(file));
          if (envText !== undefined) fs.writeFileSync(path.join(dir, '.env'), envText, { mode: 0o600 });
          for (const [name, token] of Object.entries(layout.runnerTokens ?? {})) {
            const set = spawnSync(service, ['runner', 'token', 'set', '--runner', name, dir], { env: hostEnv(), cwd: root, input: token, encoding: 'utf8' });
            if (set.status !== 0) throw new Error(`\`runner token set --runner ${name}\` exited ${set.status}:\n${set.stdout}${set.stderr}`);
          }
          for (const [name, id] of Object.entries(layout.runnerIds ?? {})) {
            runners[name] = { ...api.runner(id), id, name };
          }
        },
        winterInvoked: () => fs.existsSync(trapSentinel),
        workspaceLayout: (chunk, repo) => ({
          landed: fs.existsSync(path.join(workspace, chunk, repo, 'LANDED.md')),
          project: fs.existsSync(path.join(workspace, 'projects', repo)),
          winter: fs.existsSync(path.join(workspace, '.winter')),
        }),
        async originHead(repo, branch) {
          const result = await runCommand('git', ['--git-dir', bound[repo] ?? path.join(origins, `${repo}.git`), 'rev-parse', '--verify', '--quiet', `refs/heads/${branch}`], { env, cwd: root });
          return result.code === 0 ? result.stdout.trim() : undefined;
        },
        workerLog: (name) => (fs.existsSync(path.join(logs, name)) ? fs.readFileSync(path.join(logs, name), 'utf8') : undefined),
        mockSessions: () => readJsonDocuments(path.join(workspace, '.blizzard-mock-harness', 'sessions')),
        opencodeExports: () => readJsonDocuments(path.join(transcripts, 'mock-opencode')),
        step(name) {
          const names = Object.keys(runners);
          const target = name ?? (names.length === 1 ? names[0] : undefined);
          if (target === undefined) throw new Error(`step() needs a runner name: the host has ${names.length} runners (${names.join(', ')})`);
          const known = runners[target];
          if (known === undefined) throw new Error(`the host has no runner ${target} (it has ${names.join(', ')})`);
          return sock.stepRunner(known.id);
        },
        stepHost: () => sock.stepHost(),
        async stop() {
          sealedTokens = undefined;
          if (daemon === undefined) throw new Error('the host was never started; restart() boots it');
          leaveClock();
          return stopLive(daemon);
        },
        async kill() {
          sealedTokens = undefined;
          if (daemon === undefined) throw new Error('the host was never started; restart() boots it');
          leaveClock();
          await killLive(daemon);
        },
        async restart() {
          sealedTokens = undefined;
          leaveClock();
          if (daemon !== undefined && isAlive(daemon.pid)) await stopLive(daemon);
          await boot();
        },
        installOpencode,
      };
      if (adopted !== undefined) host.prepareStopped({ runnerIds: { [adopted.name]: adopted.runnerId }, runnerTokens: { [adopted.name]: adopted.token } });
      return host;
    } catch (error) {
      await dispose(true);
      throw error;
    }
  };

  return {
    create,
    async disposeAll() {
      const failed = testInfo.status !== testInfo.expectedStatus;
      // The hosts are independent processes: every one is disposed, and one's failure leaves the others disposed.
      const settled = await Promise.allSettled(made.splice(0).reverse().map((host) => host.dispose(failed)));
      const failures = settled.flatMap((result) => (result.status === 'rejected' ? [result.reason as unknown] : []));
      const refusals = settled.flatMap((result) => (result.status === 'fulfilled' ? result.value : []));
      if (refusals.length > 0) {
        throw new Error(`a statement guard refused in a runner host:\n${refusals.join('\n')}`, failures.length > 0 ? { cause: failures[0] } : undefined);
      }
      if (failures.length === 1) throw failures[0];
      if (failures.length > 1) throw new AggregateError(failures, 'several runner hosts failed to dispose');
    },
  };
}

/** The directory of the `winter` a worker runs, over the client this tree builds. */
export const WORKER_BIN = path.join(BLIZZARD_ROOT, 'tests/support/worker-bin');

/** The environment of a host and of every CLI that builds it: the developer's credentials and scaffold seeds left out. */
export function isolatedEnv(home: string, configHome: string, runnerEnv: Record<string, string>): NodeJS.ProcessEnv {
  const pinned = Object.keys(readContract().set);
  const env = daemonEnv(
    {
      HOME: home,
      XDG_DATA_HOME: path.join(home, '.local', 'share'),
      XDG_STATE_HOME: path.join(home, '.local', 'state'),
      XDG_CACHE_HOME: path.join(home, '.cache'),
      CLAUDE_CONFIG_DIR: path.join(home, '.claude'),
      CODEX_HOME: path.join(home, '.codex'),
    },
    configHome,
  );
  for (const name of Object.keys(env)) {
    // Every `WR_*`/`WH_*` the host reads, and its legacy `BZ_*` spelling, is a seed or a credential; the pinned ones
    // stay, and `runnerEnv` names the rest.
    if (['WR_', 'WH_', 'BZ_'].some((prefix) => name.startsWith(prefix)) && !pinned.includes(name)) delete env[name];
    // The mock's own knobs never reach the host; only the fence set below does.
    if (name.startsWith('BLIZZARD_MOCK_')) delete env[name];
  }
  // The installed `blizzard` and the workers' `winter` go first on the host's `PATH`: a command a worker runs by name
  // must resolve wherever the suite is launched from, as under `npx playwright test`.
  const cliDir = path.dirname(requireBinary(binDir(), 'blizzard'));
  env.PATH = [cliDir, WORKER_BIN, env.PATH].filter((entry) => entry !== undefined && entry !== '').join(path.delimiter);
  Object.assign(env, runnerEnv);
  return { ...env, [FENCE_VAR]: '1' };
}

/** The Claude credential the harness-health probe reads at the private home's default path: synthetic, and far from expiry. */
function writeClaudeCredential(home: string): void {
  const file = path.join(home, '.claude', '.credentials.json');
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, JSON.stringify({ claudeAiOauth: { accessToken: 'synthetic-claude-login', refreshToken: 'synthetic', expiresAt: Date.UTC(2099, 0, 1) } }), { mode: 0o600 });
}

/** The OpenCode credential the harness-health probe reads at the private data home's default path: synthetic, and only non-empty. */
function writeOpencodeCredential(home: string): void {
  const file = path.join(home, '.local', 'share', 'opencode', 'auth.json');
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, JSON.stringify({ synthetic: { type: 'api', key: 'synthetic-opencode-login' } }), { mode: 0o600 });
}

/** Every `*.json` file of `dir`, parsed, in file-name order; none when the directory is not there. */
async function readJsonDocuments<T>(dir: string): Promise<T[]> {
  if (!fs.existsSync(dir)) return [];
  return fs
    .readdirSync(dir)
    .filter((name) => name.endsWith('.json'))
    .sort()
    .map((name) => JSON.parse(fs.readFileSync(path.join(dir, name), 'utf8')) as T);
}
