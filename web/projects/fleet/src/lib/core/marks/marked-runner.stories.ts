import { signal } from '@angular/core';
import { applicationConfig, type Meta, type StoryObj } from '@storybook/angular-vite';

import { FLEET_MARKS, NO_FLEET_MARKS } from './fleet-marks';
import { MarkedRunner } from './marked-runner';

const MARKS = signal({
  ...NO_FLEET_MARKS,
  runner: new Map([['rn_1', { emoji: '🤖', iconUrl: null }]]),
  runnerHost: new Map([
    ['rn_1', { emoji: '🏠', iconUrl: null }],
    ['rn_2', { emoji: '🏠', iconUrl: null }],
  ]),
});

const meta: Meta<MarkedRunner> = {
  title: 'Core/Marked runner',
  component: MarkedRunner,
  decorators: [applicationConfig({ providers: [{ provide: FLEET_MARKS, useValue: MARKS }] })],
  args: { runnerId: 'rn_1', name: 'r-claude', host: 'xps' },
  render: (args) => ({
    props: args,
    template: `<div style="width: 140px"><fleet-marked-runner [runnerId]="runnerId" [name]="name" [host]="host" /></div>`,
  }),
};
export default meta;
type Story = StoryObj<MarkedRunner>;

export const BothMarked: Story = {};
export const HostMarked: Story = { args: { runnerId: 'rn_2' } };
export const Unmarked: Story = { args: { runnerId: 'rn_3' } };
export const NoHost: Story = { args: { host: null } };
/** The name clips; the host's mark holds. */
export const LongName: Story = { args: { runnerId: 'rn_2', name: 'a-runner-whose-name-outgrows-its-column' } };
export const LongUnmarked: Story = { args: { runnerId: 'rn_3', host: 'a-host-with-a-long-name', name: 'a-runner-with-one' } };
