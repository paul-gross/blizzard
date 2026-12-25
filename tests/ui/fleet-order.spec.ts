import { expect, test } from '../harness/fixtures';

// Host order belongs to the tenant. The observing board stays open across both writes.
test.use({ isolation: 'fresh-tenant' });

test('Fleet drag and keyboard moves reorder another open board', async ({ api, fleet, page, wideViewport }) => {
  const add = async (name: string) => {
    const runner = await fleet(`runner-${name}`);
    const host = await api.post('/api/hosts', { data: { name, adopt: [runner.runnerId] } });
    expect(host.ok).toBe(true);
    return host.body.host_id as string;
  };
  const first = await add('alpha');
  const second = await add('beta');
  await page.setViewportSize(wideViewport);
  await page.goto('/board');
  const groups = page.getByTestId('runner-host-group');
  await expect(groups.first()).toHaveAttribute('data-host', 'alpha');
  const editor = await page.context().newPage();
  await editor.setViewportSize(wideViewport);
  await editor.goto('/fleet');
  const source = editor.getByTestId(`fleet-card-${second}`);
  const target = editor.getByTestId(`fleet-card-${first}`);
  await expect(editor.getByTestId(`host-up-${second}`)).toBeEnabled();
  const from = (await source.boundingBox())!;
  const to = (await target.boundingBox())!;
  const x = from.x + from.width / 2;
  await editor.mouse.move(x, from.y + from.height / 2);
  await editor.mouse.down();
  await editor.mouse.move(x, from.y + from.height / 2 - 12, { steps: 4 });
  await editor.mouse.move(x, to.y + 3, { steps: 25 });
  await editor.mouse.up();
  await expect(groups.first()).toHaveAttribute('data-host', 'beta');
  await expect(editor.getByTestId(`host-down-${second}`)).toBeEnabled();
  await editor.getByTestId(`host-down-${second}`).press('Enter');
  await expect(groups.first()).toHaveAttribute('data-host', 'alpha');
});
