import { describe, expect, it } from 'vitest';

import { hubCommand, placeholder, shellWord, UNKNOWN_TARGET } from './hub-command.model';

const TARGET = { hubUrl: 'https://hub.example.invalid', tenantId: 'ten_a' };

describe('shellWord', () => {
  it('leaves a plain word alone and quotes anything a shell would read', () => {
    expect(shellWord('https://hub.example.invalid:8443/fleet')).toBe('https://hub.example.invalid:8443/fleet');
    expect(shellWord('two words')).toBe("'two words'");
    expect(shellWord('$(rm)')).toBe("'$(rm)'");
    expect(shellWord("it's")).toBe("'it'\\''s'");
    expect(shellWord('')).toBe("''");
  });
});

describe('hubCommand', () => {
  it('names the tenant and the hub, and runs as shown', () => {
    expect(hubCommand('Inspect', ['chunk', 'get', 'ch_1'], TARGET)).toEqual({
      label: 'Inspect',
      command: 'winter hub chunk get ch_1 --tenant ten_a --hub-url https://hub.example.invalid',
      runnable: true,
      needs: [],
    });
  });

  it('shows a placeholder for each unknown target and names what fills it', () => {
    const noHub = hubCommand('Inspect', ['chunk', 'get', 'ch_1'], { ...TARGET, hubUrl: null });
    expect(noHub.command).toBe('winter hub chunk get ch_1 --tenant ten_a --hub-url <hub>');
    expect(noHub.runnable).toBe(false);
    expect(noHub.needs).toEqual([expect.stringContaining('public_url')]);

    const noTenant = hubCommand('Inspect', ['chunk', 'get', 'ch_1'], { ...TARGET, tenantId: null });
    expect(noTenant.command).toBe('winter hub chunk get ch_1 --tenant <tenant-id> --hub-url https://hub.example.invalid');
    expect(noTenant.needs).toEqual([expect.stringContaining('tenant')]);

    expect(hubCommand('Inspect', ['chunk', 'get', 'ch_1'], UNKNOWN_TARGET).needs).toHaveLength(2);
  });

  it('does not run while an operand is the reader\'s to fill in', () => {
    const create = hubCommand('Create', ['urgency', 'create', placeholder('slug')], TARGET);
    expect(create.command).toContain('urgency create <slug> --tenant');
    expect(create.runnable).toBe(false);
    expect(create.needs).toEqual([]);
  });

  it('keeps an address and a record named Blizzard as they are', () => {
    const target = { hubUrl: 'https://blizzard.example.invalid', tenantId: 'ten_a' };
    expect(hubCommand('Edit', ['repo', 'edit', 'blizzard', '--name', placeholder('name')], target).command).toBe(
      'winter hub repo edit blizzard --name <name> --tenant ten_a --hub-url https://blizzard.example.invalid',
    );
  });

  it('takes no tenant on a command for the whole hub', () => {
    expect(hubCommand('Set', ['admin', 'settings', 'get'], TARGET, { hubWide: true }).command).not.toContain('--tenant');
  });
});
