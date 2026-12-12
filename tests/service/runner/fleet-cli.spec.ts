import { expect, runnerTest as test } from '../../harness/fixtures';

for (const client of ['python', 'winter'] as const) {
  test(`Fleet ${client} releases only the local brake once`, async ({ runnerHost, fleetCli }) => {
    const runner = runnerHost.runners['runner-local']!;
    expect((await runner.setPaused(true)).body.local_paused).toBe(true);
    const depth = await runner.bufferDepth();
    for (let attempt = 0; attempt < 2; attempt++) {
      const result = await fleetCli(client, 'runner', ['start', '--runner-url', runnerHost.url, '--runner', runner.id]);
      expect(result).toEqual({ code: 0, stderr: '', stdout: `runner ${runner.name} is no longer locally paused\n` });
      expect((await runner.status()).body.pause).toMatchObject({ local: false, hub: false });
      expect(await runner.bufferDepth()).toBe(depth + 1);
    }
  });
}
