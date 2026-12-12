import * as fs from 'node:fs';
import * as path from 'node:path';
import { expect, test, type Wire } from '../../harness/fixtures';

// A version-2 export kept from a hub that still read it — two forges and records on both, each naming a secret — is
// refused by a running hub at its version, naming version 3, and writes nothing. It declares the tenant's own project,
// so it owns its tenant.
test.use({ isolation: 'fresh-tenant' });

const KEPT = path.join(__dirname, '..', '..', 'fixtures', 'transition_era_export_v2.json');

test('test_a_kept_version_2_export_is_refused_naming_version_3_and_writes_nothing', async ({ api }) => {
  const kept = JSON.parse(fs.readFileSync(KEPT, 'utf8')) as { secrets?: string[] };
  for (const name of kept.secrets ?? []) {
    expect((await api.post('/api/secrets', { data: { name, value: 'kept-token' } })).status).toBe(201);
  }
  const before = await api.get<Wire.ConfigChangesPage>('/api/config/changes');

  const applied = await api.post<{ type: string; errors: { loc: (string | number)[]; msg: string; type: string }[] }>(
    '/api/config/apply',
    { data: kept },
  );

  expect(applied.status, JSON.stringify(applied.body)).toBe(422);
  expect(applied.body.type).toBe('urn:blizzard:problem:config-document-invalid');
  expect(applied.body.errors).toEqual([
    expect.objectContaining({ loc: ['body', 'version'], type: 'config_version_retired', msg: expect.stringContaining('version 3') }),
  ]);
  expect((await api.get<Wire.ConfigChangesPage>('/api/config/changes')).body.total).toBe(before.body.total);
  expect((await api.get<Wire.ConfigDocumentV3>('/api/config/export')).body.forges).toEqual([]);
});
