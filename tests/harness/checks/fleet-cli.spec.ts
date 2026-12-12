import * as fs from 'node:fs';
import type { FleetCli, FleetTools } from '../fleet-cli';
import { expect, runnerTest, test } from '../fixtures';

async function check(cli: FleetCli, tools: FleetTools, pin: string) {
  expect(fs.existsSync(pin)).toBe(false);
  for (const role of ['hub', 'runner'] as const) {
    const result = await cli('winter', role, ['--version']);
    expect(result).toEqual({ code: 0, stderr: '', stdout: `winter-${role} ${tools.version}\n` });
    expect(fs.readFileSync(pin, 'utf8')).toContain(`${role} = "${tools.version}"`);
  }
}
test.use({ isolation: 'common' });
test('hub world uses a test-local launcher pin', async ({ fleetCli, fleetTools }, info) => {
  await check(fleetCli, fleetTools, info.outputPath('fleet-home', '.winterrc'));
});
runnerTest('mock world uses a test-local launcher pin', async ({ fleetCli, fleetTools }, info) => {
  await check(fleetCli, fleetTools, info.outputPath('fleet-home', '.winterrc'));
});
