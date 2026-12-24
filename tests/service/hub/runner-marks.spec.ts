import { createHash } from 'node:crypto';

import { expect, test } from '../../harness/fixtures';

// A runner's own mark over a real hub, driven by the mock runner: junk refuses no registration and keeps the held mark,
// an icon the hub lacks is asked for until it is uploaded, and both members null clear the mark.
test.use({ isolation: 'fresh-tenant' });

const PNG = Buffer.from('\x89PNG\r\n\x1a\nservice-mark', 'latin1');
const DIGEST = createHash('sha256').update(PNG).digest('hex');

test('a runner marks itself, its icon is asked for once, and junk refuses no registration', async ({ api, mockRunner }) => {
  const runner = await mockRunner('marked');
  /** The digest the hub asks for in its reply to a registration stating `mark`. */
  const register = async (mark: unknown): Promise<string | null> => {
    const registered = (await runner.drive('register', { mark })).body;
    expect(registered.status).toBe(201);
    return registered.response.mark_icon_wanted;
  };
  const held = async () => {
    const read = await api.get(`/api/runners/${runner.runnerId}`);
    expect(read.status).toBe(200);
    return read.body.mark;
  };
  const upload = async (data: Buffer): Promise<number> =>
    (await runner.drive('upload-mark-icon', { media_type: 'image/png', data: data.toString('base64') })).body.status as number;

  expect(await register({ emoji: '🔥', icon_digest: null })).toBeNull();
  for (const junk of ['junk', { emoji: 'word' }, { emoji: '🔥', icon_digest: DIGEST }]) expect(await register(junk)).toBeNull();
  expect(await register({ emoji: null, icon_digest: DIGEST })).toBe(DIGEST);
  expect(await upload(Buffer.from('<svg/>'))).toBe(422);
  expect(await held()).toEqual({ emoji: '🔥', icon_digest: null });

  expect(await upload(PNG)).toBe(204);
  expect(await held()).toEqual({ emoji: null, icon_digest: DIGEST });
  expect(await register({ emoji: null, icon_digest: DIGEST })).toBeNull();

  expect(await register({ emoji: null, icon_digest: null })).toBeNull();
  expect(await held()).toBeNull();
});
