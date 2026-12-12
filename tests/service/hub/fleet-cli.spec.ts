import { expect, test } from '../../harness/fixtures';

test.use({ isolation: 'fresh-tenant' });
test('Fleet status projects the seeded tenant and its open queue', async ({ issue, fleetCli, testHub, tenant, project }) => {
  const filed = await issue('Fleet status proof');
  const argv = ['status', '--hub-url', testHub.coordinates.url, '--tenant', tenant.id, '--project', project.slug, '--json'];
  const reference = await fleetCli('python', 'hub', argv);
  expect(reference.code, reference.stderr).toBe(0);
  const candidate = await fleetCli('winter', 'hub', argv);
  expect(candidate).toEqual(reference);
  expect(JSON.parse(candidate.stdout)).toMatchObject({ chunks: [{ chunk_id: filed.chunk.chunk_id }], questions: [], runners: { runners: [] }, spend: { cost_usd: 0 } });
});
