import type { Meta, StoryObj } from '@storybook/angular-vite';

import { HostPanelView } from './host-panel-view';

const meta: Meta<HostPanelView> = {
  title: 'Runner/Host panel',
  component: HostPanelView,
  args: {
    subscriptions: [{ slug: 'claude', name: 'Claude', state: 'unsampled', windows: [], stale: false, age: null }],
    subscriptionsState: 'ready',
    runners: [{ key: 'r1', runnerId: 'r1', name: 'r-claude', tone: 'green', halted: false, badge: null, haltedReasons: [], agentsInUse: 1, maxAgents: 2, bindings: [], localPause: null, hubPaused: false }],
    pools: [{ workspaceId: 'workspace', capacity: 2, inUse: 1, envs: [], slots: [{ on: true, title: 'held' }, { on: false, title: 'free' }] }],
    poolsState: 'ready',
  },
};
export default meta;
type Story = StoryObj<HostPanelView>;
export const Loaded: Story = {};
const RUNNER = { runnerId: 'r2', agentsInUse: 0, maxAgents: 2, bindings: [], localPause: null, hubPaused: false };
export const Halted: Story = {
  args: {
    runners: [{ ...RUNNER, key: 'r2', name: 'r-halted', tone: 'red', halted: true, badge: { label: 'HALTED', tone: 'needs' }, haltedReasons: ['no token; no hub'] }],
  },
};
export const UnknownState: Story = {
  args: {
    runners: [{ ...RUNNER, key: 'r4', runnerId: 'r4', name: 'r-draining', tone: 'red', halted: true, badge: { label: 'draining', tone: 'idle' }, haltedReasons: ['draining work'] }],
  },
};
export const UnknownStatePhone: Story = { args: UnknownState.args, globals: { viewport: { value: 'phone', isRotated: false } } };
export const UnknownStatePhoneSm: Story = { args: UnknownState.args, globals: { viewport: { value: 'phone-sm', isRotated: false } } };
export const RedLight: Story = {
  args: { runners: [{ ...RUNNER, key: 'r3', runnerId: 'r3', name: 'r-cut-off', tone: 'red', halted: false, badge: null, haltedReasons: [] }] },
};
export const Loading: Story = { args: { subscriptionsState: 'loading', poolsState: 'loading' } };
export const Error: Story = { args: { subscriptionsState: 'error', poolsState: 'error' } };
export const Empty: Story = { args: { subscriptionsState: 'empty', poolsState: 'empty' } };
export const Narrow: Story = { args: Error.args, globals: { viewport: { value: 'phone-sm', isRotated: false } } };
const NOT_STARTED_SUBSCRIPTION = {
  slug: 'claude', name: 'Claude', state: 'paced' as const, stale: false, age: '[1m]',
  windows: [{ window: '5h', utilizationPct: 0, elapsedPct: 0, notStarted: true }, { window: '7d', utilizationPct: 12, elapsedPct: 40 }],
};
/** A subscription whose five-hour window has not started, beside its running weekly window. */
export const NotStartedWindow: Story = { args: { subscriptions: [NOT_STARTED_SUBSCRIPTION] } };
export const NotStartedWindowPhone: Story = { args: NotStartedWindow.args, globals: { viewport: { value: 'phone', isRotated: false } } };
