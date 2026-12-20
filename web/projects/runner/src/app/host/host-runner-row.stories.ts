import { applicationConfig, type Meta, type StoryObj } from '@storybook/angular-vite';
import { provideRouter } from '@angular/router';
import { KitDividedItem, KitDividedList } from 'fleet/kit';

import type { HostRunnerRow } from './host-runner-row.model';
import { HostRunnerRowView } from './host-runner-row';

const row: HostRunnerRow = {
  key: 'rn_1', runnerId: 'rn_1', name: 'r-claude', ref: 'rn_1', tone: 'green', halted: false,
  summary: 'Claude Code · 4 agents · 1 busy', lastTickAt: null, bindings: [], spends: [], harnesses: [],
  gates: ['build', 'deliver', 'unknown-node'], unenforceableGates: [
    { node: 'deliver', reason: 'hub-executed' }, { node: 'unknown-node', reason: 'unknown-node' },
  ],
  throttle: null, hub: null, problems: [], state: [{ label: 'IDLE', tone: 'idle', title: null }], held: [], heldPending: false, heldUnread: false, notices: [],
};
const meta: Meta<HostRunnerRowView> = {
  title: 'Runner/Host runner row', component: HostRunnerRowView,
  decorators: [applicationConfig({ providers: [provideRouter([])] })], args: { row },
};
export default meta;
type Story = StoryObj<HostRunnerRowView>;
export const GateWarnings: Story = {};
export const NoGates: Story = { args: { row: { ...row, gates: [], unenforceableGates: [] } } };
export const Phone: Story = { globals: { viewport: { value: 'phone', isRotated: false } } };
const unread: HostRunnerRow = {
  ...row, name: 'r-unread', state: [], gates: [], unenforceableGates: [], heldUnread: true,
  notices: ['runner r-unread unreachable — its status readings aren’t shown', 'runner r-unread unreachable — its chunks aren’t shown'],
};
export const Unread: Story = { args: { row: unread } };
export const UnreadPhone: Story = { args: Unread.args, globals: { viewport: { value: 'phone', isRotated: false } } };
const unknownState: HostRunnerRow = {
  ...row, name: 'r-draining', tone: 'red', halted: true, summary: null, gates: [], unenforceableGates: [],
  state: [{ label: 'draining', tone: 'idle', title: 'draining work' }],
};
export const UnknownState: Story = { args: { row: unknownState } };
export const UnknownStatePhone: Story = { args: UnknownState.args, globals: { viewport: { value: 'phone', isRotated: false } } };
export const UnknownStatePhoneSm: Story = { args: UnknownState.args, globals: { viewport: { value: 'phone-sm', isRotated: false } } };

/** The page owns the outer sequence; a row owns its held-chunk sequence. */
export const ParentListWithHeld: Story = {
  render: () => ({
    props: {
      rows: [
        { ...row, held: [
          { chunkId: 'ch_1', ref: 'C-1', projectName: 'Console', color: 'amber', node: 'build', status: { label: 'RUNNING', tone: 'running' } },
          { chunkId: 'ch_2', ref: 'C-2', projectName: 'Console', color: null, node: 'review', status: { label: 'RUNNING', tone: 'running' } },
        ] },
        { ...row, key: 'rn_2', runnerId: 'rn_2', name: 'r-codex' },
      ],
    },
    moduleMetadata: { imports: [HostRunnerRowView, KitDividedItem, KitDividedList] },
    template: `<fleet-kit-divided-list label="Runners" style="--kit-divided-list-inset-inline: 0; --kit-divided-list-inset-block: 0">
      @for (row of rows; track row.key) {
        <ng-template fleetKitDividedItem><app-host-runner-row [row]="row" /></ng-template>
      }
    </fleet-kit-divided-list>`,
  }),
};
