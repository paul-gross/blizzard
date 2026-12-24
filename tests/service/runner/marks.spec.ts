import path from 'node:path';

import { expect, runnerTest as test } from '../../harness/fixtures';

// A running host and its runner take their marks up from live settings, with no restart: each uploads its image once,
// when the mock hub asks for it, and then states what the setting holds. Every write goes through the CLI against the
// running host; every read is a request the mock hub captured.

const RUNNER = 'runner-local';
const IMAGE = path.join(__dirname, 'mark.png');

interface Marked {
  mark?: { emoji: string | null; icon_digest: string | null };
}

for (const owner of ['host', 'runner'] as const) {
  test(`a ${owner}'s image uploads once, and its mark changes and clears without a restart`, async ({ mockHub, runnerHosts }) => {
    const host = await runnerHosts.create();
    const { id } = host.runners[RUNNER]!;
    const [route, scope] = owner === 'host' ? ['/api/fleet/host', ['--host']] : ['/api/fleet/runners', ['--runner', id]];
    const iconRoute = owner === 'host' ? '/api/fleet/host/mark/icon' : `/api/fleet/runners/${id}/mark/icon`;
    const captured = async (method: string, at: string) => (await mockHub.captured.read()).body.requests.filter((request) => request.method === method && request.path === at);

    /** The mark the next completed pass states. */
    const stated = async (): Promise<Marked['mark']> => {
      const before = (await captured('POST', route)).length;
      expect((await (owner === 'host' ? host.stepHost() : host.step())).outcome).toBe('completed');
      const reports = await captured('POST', route);
      expect(reports.length).toBeGreaterThan(before);
      return (reports.at(-1)!.body as Marked).mark;
    };
    const settings = async (...args: string[]): Promise<void> => {
      const written = await host.cli(['settings', ...args, ...scope]);
      expect(written.code, written.stderr).toBe(0);
    };

    await settings('set', 'mark.icon_file', JSON.stringify(IMAGE));
    const image = await stated();
    expect(image).toEqual({ emoji: null, icon_digest: expect.stringMatching(/^[0-9a-f]{64}$/) });
    expect(await stated()).toEqual(image);
    expect((await captured('PUT', iconRoute)).map((upload) => (upload.body as { media_type: string }).media_type)).toEqual(['image/png']);

    await settings('unset', 'mark.icon_file');
    await settings('set', 'mark.emoji', '"🚂"');
    expect(await stated()).toEqual({ emoji: '🚂', icon_digest: null });
    await settings('unset', 'mark.emoji');
    expect(await stated()).toEqual({ emoji: null, icon_digest: null });
    expect(await captured('PUT', iconRoute)).toHaveLength(1);
  });
}
