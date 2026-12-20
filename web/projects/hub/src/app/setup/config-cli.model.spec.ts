import { describe, expect, it } from 'vitest';

import { cliChangeCommand, detailCliCommand } from './config-cli.model';

const TARGET = { hubUrl: 'https://hub.example.invalid', tenantId: 'ten_a' };
const AT = '--tenant ten_a --hub-url https://hub.example.invalid';

describe('cliChangeCommand', () => {
  it('names the command that changes each kind, with the record as it is slugged', () => {
    expect(cliChangeCommand('work_source', 'winter', TARGET).command).toBe(`winter hub source edit winter --name <name> ${AT}`);
    expect(cliChangeCommand('repository', 'blizzard', TARGET).command).toBe(`winter hub repo edit blizzard --name <name> ${AT}`);
    expect(cliChangeCommand('forge', 'github', TARGET).command).toBe(`winter hub forge edit github --name <name> ${AT}`);
    expect(cliChangeCommand('credential', 'gh-main', TARGET).command).toBe(`winter hub credential edit gh-main --name <name> ${AT}`);
    expect(cliChangeCommand('secret', 'gh-token', TARGET).command).toBe(`winter hub secret set gh-token ${AT}`);
  });
});

describe('detailCliCommand', () => {
  it('shows the command on a phone', () => {
    expect(detailCliCommand('mobile', 'secret', { name: 'gh-token' }, TARGET)).toEqual([
      { label: 'Change it with', command: `winter hub secret set gh-token ${AT}`, runnable: true, needs: [] },
    ]);
  });

  it('shows none on a desktop', () => {
    expect(detailCliCommand('desktop', 'secret', { name: 'gh-token' }, TARGET)).toBeNull();
  });

  it('shows none with no record, or for a built-in one', () => {
    expect(detailCliCommand('mobile', 'work_source', null, TARGET)).toBeNull();
    expect(detailCliCommand('mobile', 'work_source', { name: 'hub', built_in: true }, TARGET)).toBeNull();
  });
});
