import { provideRouter, withDisabledInitialNavigation } from '@angular/router';
import { applicationConfig, type Meta, type StoryObj } from '@storybook/angular-vite';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { hubRunner } from '../core/runners.builders';
import { resolveSelection } from './fleet-page.model';
import type { HostCard } from './host-rows.model';
import { HostDetail } from './host-detail';
import type { RunnerRow } from './runner-rows.model';

const row = (id: string): RunnerRow => ({
  ...hubRunner({ runner_id: id, runner_name: `runner-${id}`, host_id: 'hs_1', agents: 3 }),
  nowMs: 1767225600000, claims: id === '1' ? [
    { chunkId: `ch_${id}a`, shortId: 'C-0001', nodeId: 'nd_1', node: 'build', status: 'running' },
    { chunkId: `ch_${id}b`, shortId: 'C-0002', nodeId: 'nd_1', node: 'deliver', status: 'delivering' },
  ] : [], used: 2, served: [], unresolved: [], unassigned: false, subscriptionPaces: [], subscriptionName: null,
  bindingLines: [{ project: 'Blizzard', workspaceId: 'workspace-a', unreported: false, agentsInUse: 2 }],
});
const card: HostCard = {
  hostId: 'hs_1', hostName: 'build-box', online: true, connection: 'online', reportLabel: 'seen 4s ago',
  url: null, urls: [], enrolled: true, registeredAt: null, addedAt: '2026-01-01T00:00:00Z', addedBy: null,
  lastSeenLabel: 'Jan 1', reportedAgo: null, subscriptionPaces: [],
  workspaces: [
    { workspaceId: 'workspace-a', capacity: 3, inUse: 2, flag: null, environments: [] },
    { workspaceId: 'workspace-b', capacity: 2, inUse: 1, flag: null, environments: [] },
  ],
  heldChunks: new Map([['workspace-a', [
    { chunkId: 'ch_1a', shortRef: 'C-0001', nodeId: 'nd_1', step: 'build', runnerId: 'rn_1', runnerName: 'runner-1', environments: 1 },
    { chunkId: 'ch_1b', shortRef: 'C-0002', nodeId: 'nd_1', step: 'deliver', runnerId: 'rn_1', runnerName: 'runner-1', environments: 1 },
  ]], ['workspace-b', [
    { chunkId: 'ch_1a', shortRef: 'C-0001', nodeId: 'nd_1', step: 'build', runnerId: 'rn_1', runnerName: 'runner-1', environments: 1 },
  ]]]),
};
const selection = resolveSelection({ cards: [{ card, rows: [row('1'), row('2')] }], hostless: [] }, card.hostId);
if (selection?.kind !== 'host') throw new Error('Expected a host');

const meta: Meta<HostDetail> = {
  title: 'Hub fleet/Host detail', component: HostDetail,
  decorators: [applicationConfig({ providers: [provideRouter([], withDisabledInitialNavigation()), provideTanStackQuery(new QueryClient())] })],
  args: { detail: selection, canPause: true },
};
export default meta;
type Story = StoryObj<HostDetail>;
export const MultipleRunners: Story = {};
export const Phone: Story = { globals: { viewport: { value: 'phone', isRotated: false } } };
export const PhoneSmall: Story = { globals: { viewport: { value: 'phone-sm', isRotated: false } } };
