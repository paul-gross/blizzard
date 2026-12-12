import { expect, type HubApi, type Wire } from '../../harness/fixtures';

export function shell(checks: string[], pass = 'done', fail = 'escalate') {
  return {
    executor: 'runner', mode: 'shell', checks,
    judgement: { choices: {
      pass: { description: 'All selected checks passed.', to: pass },
      fail: { description: 'A check failed.', to: fail },
    } },
    retries: { max: 1, exhausted: 'escalate' },
  };
}

export function agent(prompt: string, to: string) {
  return {
    executor: 'runner', prompt: `<behavior-script>\n${prompt}\n</behavior-script>\n`,
    judgement: { prompt: "verdict('pass', 'work complete')\n", choices: { pass: { description: 'Complete.', to } } },
    retries: { max: 1, exhausted: 'escalate' },
  };
}

export async function mint(api: HubApi, entry: string, nodes: Record<string, unknown>, name = 'default-delivery') {
  const created = await api.post<Wire.GraphView>('/api/graphs', { data: { definition_yaml: JSON.stringify({ name, entry, nodes }) } });
  expect(created.status, JSON.stringify(created.body)).toBe(201);
  return created.body.graph_id;
}

export async function define(api: HubApi, owner: string, slug: string, command: string, policy = 'always') {
  const created = await api.post(`${owner}/checks`, { headers: { 'If-Match': '0' }, data: { slug, command, policy } });
  expect(created.status, JSON.stringify(created.body)).toBe(201);
  return created.body;
}

export function reports(detail: Wire.ChunkDetail) {
  return detail.artifacts.filter((asset) => asset.name === 'check-report')
    .sort((a, b) => a.epoch - b.epoch)
    .map((asset) => {
      expect(asset).toMatchObject({ kind: 'asset', node_name: 'verify', content: expect.any(String) });
      return { epoch: asset.epoch, report: JSON.parse(asset.content!) };
    });
}
