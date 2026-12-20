import type { Meta, StoryObj } from '@storybook/angular-vite';
import { ConfigRevisions } from './config-revisions';

const meta: Meta<ConfigRevisions> = {
  title: 'Hub config history/Revisions', component: ConfigRevisions,
  args: { state: 'ready', testidPrefix: 'example', rows: [
    { id: 2, revision: 2, op: 'update', fields: 'branch', at: '2026-01-02T00:00:00Z', actor: 'operator', door: 'board', changes: [{ field: 'branch', old: 'master', new: 'main' }] },
    { id: 1, revision: 1, op: 'create', fields: 'branch', at: '2026-01-01T00:00:00Z', actor: 'operator', door: 'cli', created: true, changes: [{ field: 'branch', old: '—', new: 'master' }] },
  ] },
};
export default meta;
type Story = StoryObj<ConfigRevisions>;
export const Rich: Story = {};
export const Compact: Story = { args: { compact: true } };
export const Phone: Story = { globals: { viewport: { value: 'phone', isRotated: false } } };
