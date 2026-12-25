import { moduleMetadata, type Meta, type StoryObj } from '@storybook/angular-vite';
import { formatAge } from 'fleet/core';
import { FIXTURE_NOW } from 'fleet/testing';
import { fn } from 'storybook/test';

import { escalation } from '../../core/escalation.builders';
import type { Lease } from '../../core/lease.domain';
import { WorkerLine } from '../../runners/worker-line';
import { MachineDetailView } from './chunk-detail-view';

const LEASE: Lease = {
  lease_id: 'lease_01KXKVVF1J3D6H6VYZ3XYNNEW1',
  chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9',
  graph_id: 'gr_1',
  node_id: 'nd_build',
  node_name: 'build',
  epoch: 2,
  session_id: 'sess-new',
  pid: null,
  environment_id: 'beta',
  workdir: '/ws/beta',
  created_at: '2026-07-16T11:00:00.000Z',
  last_heartbeat_at: '2026-07-16T11:59:26.000Z',
  state: 'closed',
  liveness: 'ended',
  display_status: 'needs-human',
  closure_healthy: false,
  closed_at: '2026-07-16T12:00:00.000Z',
  closure_reason: 'escalated',
  host_settings_revision: null,
  runner_settings_revision: null,
  stale_after_seconds: 3600,
  resolved_model: null,
  resolved_effort: null,
  harness_version: null,
  git_commits: [],
  harness_id: 'claude_code',
  project_id: null,
};

const ESCALATION = escalation({
  chunk_id: LEASE.chunk_id,
  lease_id: LEASE.lease_id,
  node_id: LEASE.node_id,
  epoch: LEASE.epoch,
  closed_at: '2026-07-16T12:00:00.000Z',
  resume_command: 'cd /ws/beta && claude --resume sess-new',
  wrapped_takeover_command: 'winter runner takeover ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9',
  harness_id: 'claude_code',
  harness_version: '1.2.3',
});

const meta: Meta<MachineDetailView> = {
  title: 'Runner/Machine detail',
  component: MachineDetailView,
  args: {
    lease: LEASE, escalation: ESCALATION, heartbeatLabel: '—',
    requeuePending: false, requeueError: null, requeued: false, requeue: fn(),
  },
};
export default meta;

type Story = StoryObj<MachineDetailView>;

export const Escalated: Story = {};
export const RequeuePending: Story = { args: { requeuePending: true } };
export const Requeued: Story = { args: { requeued: true } };
export const RequeueRefused: Story = { args: { requeueError: 'Chunk has an open takeover — end the interactive session first.' } };
export const NoEscalation: Story = { args: { escalation: null } };
export const Phone: Story = { args: RequeueRefused.args, globals: { viewport: { value: 'phone', isRotated: false } } };

// The dock header's worker line carries the status badge; the detail body shows the execution facts.
function liveStory(state: 'running' | 'stale' | 'spawning' | 'backing-off', ageMs: number | null): Story {
  const lease: Lease = {
    ...LEASE,
    state,
    display_status: state,
    liveness: 'live',
    created_at: new Date(FIXTURE_NOW - (ageMs ?? 0) - 5000).toISOString(),
    last_heartbeat_at: ageMs === null ? null : new Date(FIXTURE_NOW - ageMs).toISOString(),
    closed_at: null,
    closure_reason: null,
    session_id: state === 'spawning' ? null : LEASE.session_id,
    pid: state === 'running' || state === 'stale' ? 4217 : null,
  };
  return {
    args: { lease, escalation: null, heartbeatLabel: ageMs === null ? '—' : formatAge(ageMs) },
    decorators: [moduleMetadata({ imports: [WorkerLine] })],
    render: (args) => ({
      props: args,
      template: `
        <app-worker-line [lease]="lease" [showNode]="false" wrapping />
        <app-machine-detail-view [lease]="lease" [heartbeatLabel]="heartbeatLabel" />`,
    }),
  };
}

export const Running: Story = liveStory('running', 34_000);
export const Stale: Story = liveStory('stale', 3_900_000);
export const Spawning: Story = liveStory('spawning', null);
export const BackingOff: Story = liveStory('backing-off', 120_000);
