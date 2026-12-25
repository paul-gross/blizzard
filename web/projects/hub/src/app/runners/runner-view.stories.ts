import { provideRouter, withDisabledInitialNavigation } from '@angular/router';
import { applicationConfig, type Meta, type StoryObj } from '@storybook/angular-vite';
import { hubRunner } from '../core/runners.builders';
import type { RunnerRow } from './runner-rows.model';
import type { HostCard } from './host-rows.model';
import { RunnerPanelView } from './runner-view';

const rows: RunnerRow[] = ['one', 'two'].map((id) => ({
  ...hubRunner({ runner_id: id, runner_name: `runner-${id}`, host_id: 'hs_1', agents: 3 }),
  nowMs: 1767225600000, claims: [], used: 0, served: [], unresolved: [], unassigned: false,
  subscriptionPaces: [], subscriptionName: null, bindingLines: [],
}));
const card: HostCard = {
  hostId: 'hs_1', hostName: 'build-box', online: true, connection: 'online', reportLabel: 'seen 4s ago',
  url: null, urls: [], enrolled: true, registeredAt: null, addedAt: '2026-01-01T00:00:00Z', addedBy: null,
  lastSeenLabel: 'Jan 1', reportedAgo: null, subscriptionPaces: [], heldChunks: new Map(),
  workspaces: [{ workspaceId: 'workspace-a', capacity: 3, inUse: 1, flag: null, environments: [] }],
};
const meta: Meta<RunnerPanelView> = {
  title: 'Hub fleet/Runner rail', component: RunnerPanelView,
  decorators: [applicationConfig({ providers: [provideRouter([], withDisabledInitialNavigation())] })],
  args: { now: 1767225600000, state: 'ready', rows, cards: [card] },
};
export default meta;
type Story = StoryObj<RunnerPanelView>;
export const Rail: Story = {};
export const MobileOverview: Story = { args: { mobileOverview: true, canPause: true }, globals: { viewport: { value: 'phone', isRotated: false } } };
export const MobileSmall: Story = { args: { mobileOverview: true, canPause: true }, globals: { viewport: { value: 'phone-sm', isRotated: false } } };
