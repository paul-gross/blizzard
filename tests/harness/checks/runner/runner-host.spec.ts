import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { mockBinDir, requireBinary } from '../../env';
import { isAlive } from '../../daemons/process';
import { expect, runnerTest as test } from '../../fixtures';
import { runnerHostBuilder } from '../../runner-host';
import { HOST_CONFIG_FILE, hasConfigFile, hostConfigFile, writableHostConfigFile } from '../../config-file';

function groupAlive(pid: number): boolean {
  try {
    process.kill(-pid, 0);
    return true;
  } catch {
    return false;
  }
}

test('a default host boots stepped, and a step completes', async ({ runnerHost }) => {
  const runner = runnerHost.runners['runner-local'];
  expect(runner).toBeDefined();
  // Stepped: nothing has run a pass until the test asks.
  expect((await runner?.status())?.body.last_tick_at).toBeNull();
  const pass = await runnerHost.step();
  expect(pass.outcome).toBe('completed');
  const status = await runner?.status();
  expect(status?.status).toBe(200);
  expect(status?.body.runner_id).toBe(runner?.id);
  expect(status?.body.last_tick_at).not.toBeNull();
  expect(fs.existsSync(runnerHost.socket)).toBe(true);
  expect(isAlive(runnerHost.pid as number)).toBe(true);
  expect((await runnerHost.stepHost()).outcome).toBe('completed');
});

test('a host over a test-initialized directory serves that directory’s runner, which survives dispose', async ({ runnerHosts, scratchDirs, mockHub }) => {
  const dir = scratchDirs.make('adopted');
  const init = await scratchDirs.cli(['init', dir, '--hub', mockHub.url]);
  expect(init.code, init.stdout + init.stderr).toBe(0);

  const host = await runnerHosts.create({ runnerDir: dir });
  expect(host.dir).toBe(dir);
  expect(Object.keys(host.runners)).toEqual(['runner-local']);
  const runner = host.runners['runner-local']!;
  expect((await mockHub.fleetOf(host, 'runner-local').get('/api/fleet/identity')).body.runner_id).toBe(runner.id);
  expect((await host.step()).outcome).toBe('completed');
  expect((await runner.status()).body.runner_id).toBe(runner.id);

  await host.stop();
  expect(hasConfigFile(dir, HOST_CONFIG_FILE)).toBe(true);
});

test('a test-owned directory receives the enabled OpenCode scaffold without another enrollment', async ({ runnerHosts, scratchDirs, mockHub }) => {
  const dir = scratchDirs.make('opencode');
  const init = await scratchDirs.cli(['init', dir, '--hub', mockHub.url]);
  expect(init.code, init.stdout + init.stderr).toBe(0);
  const store = fs.readFileSync(path.join(dir, 'data', 'host.db'));
  const before = (await mockHub.captured.read()).body.requests;
  const host = await runnerHosts.create({ runnerDir: dir, runnerStarted: false, runnerConfig: { runner: [{ name: 'runner-local', opencode: { enabled: true, binary: '${mockBin}/mock-opencode' } }] } });
  expect(fs.existsSync(path.join(dir, 'opencode-worker-config.json'))).toBe(true);
  expect(fs.readFileSync(path.join(dir, 'data', 'host.db'))).toEqual(store);
  expect((await mockHub.captured.read()).body.requests).toEqual(before);
  await host.restart();
  expect((await host.step()).outcome).toBe('completed');
});

test('a scaffold failure leaves enrolled runner ids in the ledger', async ({ runnerHosts, ledger }) => {
  const before = new Set(ledger.ids('runner'));
  await expect(runnerHosts.create({ runnerConfig: {
    workspace: [{ id: 'workspace-local', provider: 'no-such-provider' }],
    runner: [{ name: 'runner-local', opencode: { enabled: true, binary: '${mockBin}/mock-opencode' } }],
  } })).rejects.toThrow(/provider must be/);
  expect(ledger.ids('runner').filter((id) => !before.has(id))).toHaveLength(1);
});

test('an external OpenCode worker config is left unchanged', async ({ runnerHosts, scratchDirs }) => {
  const external = path.join(scratchDirs.make('external'), 'worker.json');
  const contents = '{"custom":"do not overwrite"}\n';
  fs.writeFileSync(external, contents);
  const host = await runnerHosts.create({ runnerStarted: false, runnerConfig: {
    runner: [{ name: 'runner-local', opencode: { enabled: true, binary: '${mockBin}/mock-opencode', worker_config_path: external } }],
  } });
  expect(fs.readFileSync(external, 'utf8')).toBe(contents);
  expect(host.hostFile()).toContain(external);
});

for (const present of [false, true]) {
  test(`OpenCode 1 reconciles an ${present ? 'existing' : 'absent'} custom host config`, async ({ runnerHosts, scratchDirs, mockHub }) => {
    const dir = scratchDirs.make('custom-config');
    const init = await scratchDirs.cli(['init', dir, '--hub', mockHub.url]);
    expect(init.code, init.stdout + init.stderr).toBe(0);
    const config = path.join(dir, 'custom', 'worker.json');
    const plugin = path.join(dir, 'plugins', 'blizzard-heartbeat.ts');
    fs.rmSync(plugin, { force: true });
    if (present) {
      fs.mkdirSync(path.dirname(config), { recursive: true });
      fs.writeFileSync(config, 'existing custom config\n');
    }
    await runnerHosts.create({ runnerDir: dir, runnerStarted: false, runnerConfig: {
      runner: [{ name: 'runner-local', opencode: { enabled: true, binary: '${mockBin}/mock-opencode', worker_config_path: config } }],
    } });
    if (present) expect(fs.readFileSync(config, 'utf8')).toBe('existing custom config\n');
    else expect(JSON.parse(fs.readFileSync(config, 'utf8')).plugin).toContain(`file://${fs.realpathSync(plugin)}`);
    expect(fs.statSync(plugin).size).toBeGreaterThan(0);
  });
}

for (const present of [false, true]) {
  test(`OpenCode 2 leaves an ${present ? 'existing' : 'absent'} custom config and plugin alone`, async ({ runnerHosts, scratchDirs, mockHub }) => {
    const dir = scratchDirs.make('opencode2');
    const init = await scratchDirs.cli(['init', dir, '--hub', mockHub.url]);
    expect(init.code, init.stdout + init.stderr).toBe(0);
    const config = path.join(dir, 'custom', 'worker.json');
    const plugin = path.join(dir, 'plugins', 'blizzard-heartbeat.ts');
    fs.rmSync(plugin, { force: true });
    if (present) {
      fs.mkdirSync(path.dirname(config), { recursive: true });
      fs.writeFileSync(config, 'operator config\n');
    }
    await runnerHosts.create({ runnerDir: dir, runnerStarted: false, runnerConfig: {
      runner: [{ name: 'runner-local', opencode: { enabled: true, binary: '${mockOpencode2}', worker_config_path: config } }],
    } });
    if (present) expect(fs.readFileSync(config, 'utf8')).toBe('operator config\n');
    else expect(fs.existsSync(config)).toBe(false);
    expect(fs.existsSync(plugin)).toBe(false);
  });
}

for (const present of ['config', 'plugin'] as const) {
  test(`a partial OpenCode scaffold preserves the existing ${present} and writes the missing file`, async ({ runnerHosts, scratchDirs, mockHub }) => {
    const dir = scratchDirs.make(`partial-${present}`);
    const init = await scratchDirs.cli(['init', dir, '--hub', mockHub.url]);
    expect(init.code, init.stdout + init.stderr).toBe(0);
    const config = path.join(dir, 'opencode-worker-config.json');
    const plugin = path.join(dir, 'plugins', 'blizzard-heartbeat.ts');
    const existing = present === 'config' ? config : plugin;
    const missing = present === 'config' ? plugin : config;
    fs.rmSync(missing, { force: true });
    fs.mkdirSync(path.dirname(existing), { recursive: true });
    fs.writeFileSync(existing, 'existing sentinel\n');
    expect(fs.existsSync(missing)).toBe(false);
    await runnerHosts.create({ runnerDir: dir, runnerStarted: false, runnerConfig: {
      runner: [{ name: 'runner-local', opencode: { enabled: true, binary: '${mockBin}/mock-opencode' } }],
    } });
    expect(fs.readFileSync(existing, 'utf8')).toBe('existing sentinel\n');
    expect(fs.statSync(missing).size).toBeGreaterThan(0);
  });
}

test('a symlinked plugin is left alone while the missing config is created', async ({ runnerHosts, scratchDirs, mockHub }) => {
  const dir = scratchDirs.make('symlink-host');
  const init = await scratchDirs.cli(['init', dir, '--hub', mockHub.url]);
  expect(init.code, init.stdout + init.stderr).toBe(0);
  const external = path.join(scratchDirs.make('symlink-external'), 'plugin.ts');
  fs.writeFileSync(external, 'external sentinel\n');
  fs.mkdirSync(path.join(dir, 'plugins'), { recursive: true });
  fs.rmSync(path.join(dir, 'opencode-worker-config.json'), { force: true });
  fs.rmSync(path.join(dir, 'plugins', 'blizzard-heartbeat.ts'), { force: true });
  fs.symlinkSync(external, path.join(dir, 'plugins', 'blizzard-heartbeat.ts'));
  await runnerHosts.create({ runnerDir: dir, runnerStarted: false, runnerConfig: {
    runner: [{ name: 'runner-local', opencode: { enabled: true, binary: '${mockBin}/mock-opencode' } }],
  } });
  expect(fs.readFileSync(external, 'utf8')).toBe('external sentinel\n');
  expect(fs.lstatSync(path.join(dir, 'plugins', 'blizzard-heartbeat.ts')).isSymbolicLink()).toBe(true);
  expect(fs.existsSync(path.join(dir, 'opencode-worker-config.json'))).toBe(true);
});

test('init host file is captured before the fixture overlay', async ({ runnerHost }) => {
  const current = fs.readFileSync(hostConfigFile(runnerHost.dir), 'utf8');
  expect(runnerHost.hostFile()).toBe(current);
  expect(runnerHost.initHostFile).not.toBe(current);
  expect(runnerHost.initHostFile).toContain('runner-local');
});

test('a takeover command receives stdin under the host fence without interpreting its text', async ({ runnerHost }) => {
  const marker = 'human takeover: $HOME ; quotation marks';
  const command = `${JSON.stringify(process.execPath)} -e 'process.stdin.setEncoding("utf8"); let text = ""; process.stdin.on("data", chunk => text += chunk); process.stdin.on("end", () => { console.log(JSON.stringify({ text, fence: process.env.BLIZZARD_MOCK_HARNESS_FENCE, home: process.env.HOME })); });'`;
  const result = await runnerHost.shell(command, `${marker}\n`);
  expect(result.code, result.stderr).toBe(0);
  expect(JSON.parse(result.stdout)).toEqual({ text: `${marker}\n`, fence: '1', home: runnerHost.home });
});

test.describe('a profile that cannot be a host is refused before any process starts', () => {
  const refused: [string, Record<string, unknown>, RegExp][] = [
    ['an unknown key', { nonsense_key: 'x' }, /nonsense_key: not a key the host declares/],
    ['a deprecated key', { workspace_root: '/x' }, /workspace_root: deprecated/],
    ['a mistyped key', { runner: [{ name: 'runner-local', agents: 'two' }] }, /runner\[\]\.agents: declared integer, the profile has string/],
    ['an undeclared placeholder', { runner: [{ name: 'runner-local', runner_prompt_file: '${idp}/x' }] }, /\$\{idp\} is not a placeholder/],
    ['a key the CLI owns', { hub_url: 'http://x' }, /hub_url: the CLI or the fixture owns it/],
    ['a key the fixture owns', { port: 1n }, /port: the CLI or the fixture owns it/],
  ];
  for (const [what, config, message] of refused) {
    test(what, async ({ runnerHosts, mockHub }) => {
      await expect(runnerHosts.create({ runnerConfig: config as never })).rejects.toThrow(message);
      // Nothing enrolled: the mock hub never heard from a host.
      expect((await mockHub.captured.read()).body.requests).toEqual([]);
    });
  }
});

test('a socket path over the limit is refused before init, naming the path and the limit', async ({ mockHub, worldContext, ledger, vendorUsage }, testInfo) => {
  const scratchRoot = path.join(os.tmpdir(), 'x'.repeat(120));
  const builder = runnerHostBuilder({ hub: { url: mockHub.url }, context: worldContext, ledger, testInfo, vendor: vendorUsage, scratchRoot });
  await expect(builder.create({ runnerDir: path.join(scratchRoot, 'h') })).rejects.toThrow(/host\.sock is \d+ bytes, over the 107-byte limit/);
  expect(fs.existsSync(scratchRoot)).toBe(false);
  expect((await mockHub.captured.read()).body.requests).toEqual([]);
});

test('a setup that fails after the host process spawned leaves no process and no scratch root', async ({ mockHub, worldContext, ledger, vendorUsage }, testInfo) => {
  const scratchRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'bzh-check-'));
  const runtimeRoot = fs.mkdtempSync(path.join(os.tmpdir(), 's-'));
  try {
    const builder = runnerHostBuilder({ hub: { url: mockHub.url }, context: worldContext, ledger, testInfo, vendor: vendorUsage, scratchRoot, runtimeRoot });
    // A workspace provider the host does not know: the process starts, and exits before it answers.
    const config = { workspace: [{ id: 'workspace-local', provider: 'no-such-provider' }] };
    await expect(builder.create({ runnerConfig: config })).rejects.toThrow(/exited early|did not answer/);
    expect(fs.readdirSync(scratchRoot)).toEqual([]);
    expect(fs.readdirSync(runtimeRoot)).toEqual([]);
    await builder.disposeAll();
  } finally {
    fs.rmSync(scratchRoot, { recursive: true, force: true });
    fs.rmSync(runtimeRoot, { recursive: true, force: true });
  }
});

test('a host takes its workspace from the fixture mint output, with no workspace-only path lookup', async ({ mockHub, worldContext, ledger, vendorUsage }, testInfo) => {
  const scratchRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'bzh-check-'));
  const runtimeRoot = fs.mkdtempSync(path.join(os.tmpdir(), 's-'));
  const shimDir = fs.mkdtempSync(path.join(os.tmpdir(), 'bzh-shim-'));
  const calls = path.join(shimDir, 'calls');
  const previous = process.env.BLIZZARD_MOCK_BIN_DIR;
  try {
    const real = requireBinary(mockBinDir(), 'blizzard-mock-fixture');
    const shim = path.join(shimDir, 'blizzard-mock-fixture');
    fs.writeFileSync(shim, `#!/bin/sh\necho "$*" >> '${calls}'\nexec '${real}' "$@"\n`, { mode: 0o755 });
    process.env.BLIZZARD_MOCK_BIN_DIR = shimDir;
    const builder = runnerHostBuilder({ hub: { url: mockHub.url }, context: worldContext, ledger, testInfo, vendor: vendorUsage, scratchRoot, runtimeRoot });
    const host = await builder.create();
    const verbs = fs.readFileSync(calls, 'utf8').trim().split('\n').map((line) => line.split(' ')[0]);
    expect(verbs.filter((verb) => verb === 'mint')).toHaveLength(1);
    const lookups = fs.readFileSync(calls, 'utf8').trim().split('\n').filter((line) => line.startsWith('path'));
    expect(lookups).toHaveLength(1);
    expect(lookups[0]).toContain('--part origins');
    expect(fs.existsSync(host.workspace)).toBe(true);
    await builder.disposeAll();
  } finally {
    if (previous === undefined) delete process.env.BLIZZARD_MOCK_BIN_DIR;
    else process.env.BLIZZARD_MOCK_BIN_DIR = previous;
    for (const dir of [scratchRoot, runtimeRoot, shimDir]) fs.rmSync(dir, { recursive: true, force: true });
  }
});

test.describe('independent worlds', () => {
  test.describe.configure({ mode: 'serial' });
  let first: { dir: string; url: string; hub: string } | undefined;

  test('the first test’s host', async ({ runnerHost, mockHub }) => {
    first = { dir: runnerHost.dir, url: runnerHost.url, hub: mockHub.url };
    expect((await runnerHost.api.runners()).ok).toBe(true);
  });

  test('the second test’s host shares nothing with it', async ({ runnerHost, mockHub }) => {
    expect(first).toBeDefined();
    expect(runnerHost.dir).not.toBe(first?.dir);
    expect(runnerHost.url).not.toBe(first?.url);
    expect(mockHub.url).not.toBe(first?.hub);
    expect(fs.existsSync(first?.dir as string)).toBe(false);
  });
});

test.describe('a profile naming a second runner', () => {
  test.use({ runnerConfig: { runner: [{ name: 'runner-two', projects: [{ project: 'default', workspace: 'workspace-local' }] }] } });

  test('gets it through add; both enroll at the test’s mock hub, each steps by name, and step() alone refuses', async ({ runnerHost }) => {
    expect(Object.keys(runnerHost.runners).sort()).toEqual(['runner-local', 'runner-two']);
    const [one, two] = [runnerHost.runners['runner-local'], runnerHost.runners['runner-two']];
    expect(one?.id).not.toBe(two?.id);
    for (const name of ['runner-local', 'runner-two']) expect((await runnerHost.step(name)).outcome).toBe('completed');
    expect((await one?.status())?.body.last_tick_at).not.toBeNull();
    expect((await two?.status())?.body.last_tick_at).not.toBeNull();
    expect(() => runnerHost.step()).toThrow(/needs a runner name/);
  });
});

test('stop and kill end the host’s whole process group', async ({ runnerHosts }) => {
  const stopped = await runnerHosts.create();
  const stoppedPid = stopped.pid as number;
  await stopped.stop();
  expect(groupAlive(stoppedPid)).toBe(false);
  const killed = await runnerHosts.create();
  const killedPid = killed.pid as number;
  await killed.kill();
  expect(groupAlive(killedPid)).toBe(false);
});

test('restart comes back on the same directory and address with a new pid', async ({ runnerHost }) => {
  const before = { dir: runnerHost.dir, url: runnerHost.url, pid: runnerHost.pid, id: runnerHost.runners['runner-local']?.id };
  await runnerHost.restart();
  expect(runnerHost.pid).not.toBe(before.pid);
  expect(runnerHost.dir).toBe(before.dir);
  expect(runnerHost.url).toBe(before.url);
  expect((await runnerHost.runners['runner-local']?.status())?.body.runner_id).toBe(before.id);
  expect((await runnerHost.step()).outcome).toBe('completed');
});

test.describe('an unstarted host', () => {
  test.use({ runnerStarted: false });

  test('has its files and no process; restart() is its first boot', async ({ runnerHost }) => {
    expect(runnerHost.pid).toBeUndefined();
    expect(hasConfigFile(runnerHost.dir, HOST_CONFIG_FILE)).toBe(true);
    for (const name of ['.env', 'data']) expect(fs.existsSync(path.join(runnerHost.dir, name))).toBe(true);
    await runnerHost.restart();
    expect(runnerHost.pid).toBeDefined();
    expect((await runnerHost.step()).outcome).toBe('completed');
  });

  test('prepares documented files before boot and refuses live changes', async ({ runnerHost }) => {
    const name = 'runner-local';
    runnerHost.prepareStopped({ runnerSubscriptions: { [name]: 'missing' } });
    await runnerHost.restart();
    expect((await runnerHost.api.health()).status).toBe(200);
    // The prepared file took: the runner names a subscription the host does not hold, so it runs as naming none.
    expect(runnerHost.hostFile()).toContain('subscription = "missing"');
    expect((await runnerHost.runners[name]?.status())?.status).toBe(200);
    expect(() => runnerHost.prepareStopped({ runnerSubscriptions: { [name]: 'anthropic' } })).toThrow(/stop the host/);
    await runnerHost.stop();
    runnerHost.prepareStopped({ runnerSubscriptions: { [name]: 'anthropic' } });
    await runnerHost.restart();
    expect((await runnerHost.runners[name]?.status())?.status).toBe(200);
  });

  test('rejects unknown runner names and carries enrolled tokens and an explicit id into first boot', async ({ runnerHost, mockHub }) => {
    const name = 'runner-local';
    const configFile = writableHostConfigFile(runnerHost.dir);
    const envFile = path.join(runnerHost.dir, '.env');
    const before = { config: fs.readFileSync(configFile, 'utf8'), env: fs.readFileSync(envFile, 'utf8'), id: runnerHost.runners[name]?.id };
    expect(() => runnerHost.prepareStopped({ runnerSubscriptions: { [name]: 'missing' }, runnerIds: { absent: 'rn_wrong' } })).toThrow(/no runner absent/);
    expect(() => runnerHost.prepareStopped({ runnerIds: { [name]: 'rn_wrong' }, runnerTokens: { [name]: 'bad\ntoken' } })).toThrow(/contains a newline/);
    expect(fs.readFileSync(configFile, 'utf8')).toBe(before.config);
    expect(fs.readFileSync(envFile, 'utf8')).toBe(before.env);
    expect(runnerHost.runners[name]?.id).toBe(before.id);
    const enrolled = (await mockHub.seed.runner({ name: 'standalone' })).body;
    // `runner token set` refuses a runner the store does not name, so the store starts over for the enrolled runner.
    runnerHost.removeStore();
    expect((await runnerHost.cli(['migrate'])).code).toBe(0);
    runnerHost.prepareStopped({ runnerIds: { [name]: enrolled.runner_id }, runnerTokens: { [name]: enrolled.token } });
    expect(runnerHost.runners[name]?.id).toBe(enrolled.runner_id);
    expect(runnerHost.hubTokens().runners[name]).toBe(enrolled.token);
    expect(fs.readFileSync(path.join(runnerHost.dir, '.env'), 'utf8')).not.toMatch(/(WR|BZ)_HUB_TOKEN_/);
    await runnerHost.restart();
    expect((await runnerHost.api.health()).status).toBe(200);
    // The hub resolves the carried token to the enrolled runner, which it holds under no host, so the runner is not held.
    await runnerHost.step();
    expect((await runnerHost.runners[name]?.status())?.body.identity?.state).toBe('not_held');
  });
});

test.describe('a timed host', () => {
  test.use({ runnerLoop: 'timed', runnerConfig: { tick_seconds: 1 } });

  test('completes a pass without a step', async ({ runnerHost }) => {
    const runner = runnerHost.runners['runner-local'];
    await expect.poll(async () => (await runner?.status())?.body.last_tick_at, { timeout: 30_000 }).not.toBeNull();
  });
});

test('a step during a pass in progress is rejected with the host log attached', async ({ runnerHost }) => {
  const settled = await Promise.allSettled(Array.from({ length: 8 }, () => runnerHost.step()));
  const rejected = settled.filter((result): result is PromiseRejectedResult => result.status === 'rejected');
  expect(settled.some((result) => result.status === 'fulfilled')).toBe(true);
  expect(rejected.length).toBeGreaterThan(0);
  expect(String(rejected[0]?.reason)).toMatch(/answered 409.*tick_in_progress[\s\S]*host log:/);
});

test.describe('no ambient credentials', () => {
  const ambient = { WR_HOST_TOKEN: 'ambient-host', WR_HUB_TOKEN_OTHER: 'ambient-hub', CLAUDE_CONFIG_DIR: '/ambient/claude', CODEX_HOME: '/ambient/codex', BZ_WORKSPACE_ROOT: '/ambient/ws' };

  test('the host process carries none of the developer’s, and a default stepHost sends no vendor request', async ({ runnerHosts, vendorUsage }) => {
    // The developer's environment, as the worker has it, for the span of the host's build.
    const held = Object.fromEntries(Object.keys(ambient).map((name) => [name, process.env[name]]));
    Object.assign(process.env, ambient);
    let host;
    try {
      host = await runnerHosts.create();
    } finally {
      for (const [name, value] of Object.entries(held)) {
        if (value === undefined) delete process.env[name];
        else process.env[name] = value;
      }
    }
    const environ = Object.fromEntries(
      fs
        .readFileSync(`/proc/${host.pid}/environ`, 'utf8')
        .split('\0')
        .filter((entry) => entry.includes('='))
        .map((entry) => [entry.slice(0, entry.indexOf('=')), entry.slice(entry.indexOf('=') + 1)]),
    );
    expect(environ.HOME).toBe(host.home);
    expect(environ.CLAUDE_CONFIG_DIR?.startsWith(host.home)).toBe(true);
    expect(environ.CODEX_HOME?.startsWith(host.home)).toBe(true);
    expect(environ.XDG_CONFIG_HOME?.startsWith(host.home)).toBe(true);
    expect(environ.BLIZZARD_MOCK_HARNESS_FENCE).toBe('1');
    expect(Object.keys(environ).filter((name) => /^(WR|BZ)_(HOST_TOKEN|HUB_TOKEN)/.test(name))).toEqual([]);
    // `init` reads no `BZ_WORKSPACE_*`: the ambient root reaches neither the scaffold nor the host file.
    expect(host.initHostFile).not.toContain(ambient.BZ_WORKSPACE_ROOT);
    expect(host.hostFile()).not.toContain(ambient.BZ_WORKSPACE_ROOT);
    expect((await host.stepHost()).outcome).toBe('completed');
    expect(vendorUsage.requests).toEqual([]);
  });

  test('runnerEnv naming a pinned variable or the fence is refused', async ({ runnerHosts }) => {
    await expect(runnerHosts.create({ runnerEnv: { WR_LOG_FORMAT: 'text' } })).rejects.toThrow(/runnerEnv WR_LOG_FORMAT: .*sets it/);
    await expect(runnerHosts.create({ runnerEnv: { BZ_LOG_FORMAT: 'text' } })).rejects.toThrow(/runnerEnv BZ_LOG_FORMAT: .*sets it/);
    await expect(runnerHosts.create({ runnerEnv: { BLIZZARD_MOCK_HARNESS_FENCE: '0' } })).rejects.toThrow(/runnerEnv BLIZZARD_MOCK_HARNESS_FENCE/);
  });
});

test('several hosts are all disposed at once, and their statement-guard refusals are reported in one error', async ({ mockHub, worldContext, ledger, vendorUsage }, testInfo) => {
  const scratchRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'bzh-check-'));
  const runtimeRoot = fs.mkdtempSync(path.join(os.tmpdir(), 's-'));
  try {
    const builder = runnerHostBuilder({ hub: { url: mockHub.url }, context: worldContext, ledger, testInfo, vendor: vendorUsage, scratchRoot, runtimeRoot });
    const hosts = [await builder.create(), await builder.create()];
    const pids = hosts.map((host) => host.pid as number);
    hosts.forEach((host, at) => {
      fs.appendFileSync(host.logPath, `${JSON.stringify({ event: 'sweep pass failed', error: `UnscopedRunnerStatement: host ${at}` })}\n`);
    });
    const error = await builder.disposeAll().then(
      () => undefined,
      (caught: unknown) => caught as Error,
    );
    expect(error?.message).toMatch(/a statement guard refused in a runner host/);
    expect(error?.message).toContain('UnscopedRunnerStatement: host 0');
    expect(error?.message).toContain('UnscopedRunnerStatement: host 1');
    for (const pid of pids) expect(isAlive(pid)).toBe(false);
    expect(fs.readdirSync(scratchRoot)).toEqual([]);
    expect(fs.readdirSync(runtimeRoot)).toEqual([]);
  } finally {
    fs.rmSync(scratchRoot, { recursive: true, force: true });
    fs.rmSync(runtimeRoot, { recursive: true, force: true });
  }
});
