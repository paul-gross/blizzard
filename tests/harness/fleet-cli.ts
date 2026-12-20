import * as fs from 'node:fs';
import * as http from 'node:http';
import type { AddressInfo } from 'node:net';
import * as path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { type CliResult, runCommand } from './cli';
import { BLIZZARD_ROOT, requireBinary } from './env';

export interface FleetTools { version: string; launcher: string }
interface WorkerInput { url: string; leaseId: string; token: string; input?: string }
type Invoke = (client: 'python' | 'winter', role: 'hub' | 'runner', args: string[], worker?: WorkerInput) => Promise<CliResult>;
export type FleetCli = Invoke & { observeSessionEnd: typeof observeSessionEnd; sessionEndCount: typeof sessionEndCount };

/** The hook appends a fact, not a lease status change. Read it independently of the HTTP acknowledgement. */
function sessionEndCount(dir: string, leaseId: string) {
  const db = new DatabaseSync(path.join(dir, 'data/host.db'), { readOnly: true });
  try {
    return Number(db.prepare('SELECT count(*) AS total FROM session_ends WHERE lease_id = ?').get(leaseId)!.total);
  } finally {
    db.close();
  }
}

/** The hook exits zero even on refusal. Relay its single call and observe the real runner's reply. */
async function observeSessionEnd(worker: WorkerInput, invoke: (worker: WorkerInput) => Promise<CliResult>) {
  const target = new URL(worker.url);
  const calls: { method?: string; path?: string; status?: number; body: string }[] = [];
  const server = http.createServer((request, response) => {
    const upstream = http.request({
      hostname: target.hostname, port: target.port, path: request.url, method: request.method,
      headers: { ...request.headers, host: target.host },
    }, (reply) => {
      response.writeHead(reply.statusCode!, reply.headers);
      let body = '';
      reply.on('data', (chunk) => { body += chunk; });
      reply.on('end', () => calls.push({ method: request.method, path: request.url, status: reply.statusCode, body }));
      reply.pipe(response);
    });
    upstream.on('error', () => response.destroy());
    response.on('close', () => upstream.destroy());
    request.pipe(upstream);
  });
  await new Promise<void>((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });
  try {
    const { port } = server.address() as AddressInfo;
    const result = await invoke({ ...worker, url: `http://127.0.0.1:${port}${target.pathname}` });
    return { result, calls };
  } finally {
    server.closeAllConnections();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
}

export async function prepareFleet(): Promise<FleetTools> {
  const result = await runCommand(path.join(BLIZZARD_ROOT, 'scripts/fleet-cli-setup'), [], { env: process.env, timeoutMs: 600_000 });
  if (result.code !== 0) throw new Error(result.stderr);
  return { version: result.stdout.trim(), launcher: requireBinary(path.join(BLIZZARD_ROOT, 'target/fleet/launcher/debug'), 'winter') };
}

export function fleetClient(tools: FleetTools, home: string): FleetCli {
  fs.mkdirSync(home, { recursive: true });
  const env = { HOME: home, XDG_CONFIG_HOME: path.join(home, 'config'), XDG_CACHE_HOME: path.join(home, 'cache'), XDG_DATA_HOME: path.join(home, 'data'), PATH: process.env.PATH, LANG: 'C.UTF-8' };
  const installed = new Set<string>();
  const invoke: Invoke = async (client, role, args, worker) => {
    if (client === 'winter' && !installed.has(role)) {
      const result = await runCommand(path.join(BLIZZARD_ROOT, 'scripts/fleet-cli-package'), [role], { env: { ...env, RUSTUP_HOME: process.env.RUSTUP_HOME ?? path.join(process.env.HOME!, '.rustup') } });
      if (result.code !== 0) throw new Error(result.stderr);
      installed.add(role);
      fs.writeFileSync(path.join(home, '.winterrc'), '[versions]\n' + [...installed].map((key) => `${key} = "${tools.version}"\n`).join(''));
    }
    const base = client === 'winter' ? { ...env, WINTER_OFFLINE: '1' } : env;
    const commandEnv = worker ? {
      ...base, BLIZZARD_RUNNER_URL: worker.url, BLIZZARD_LEASE_ID: worker.leaseId, BLIZZARD_LEASE_TOKEN: worker.token,
    } : base;
    return runCommand(client === 'winter' ? tools.launcher : requireBinary(path.join(BLIZZARD_ROOT, 'tests/fleet-cli'), 'reference'), [role, ...args], {
      cwd: home, env: commandEnv, input: worker?.input,
    });
  };
  return Object.assign(invoke, { observeSessionEnd, sessionEndCount });
}
