import { signal } from '@angular/core';
import { applicationConfig, type Meta, type StoryObj } from '@storybook/angular-vite';

import { FLEET_MARKS, NO_FLEET_MARKS } from './fleet-marks';
import { MarkedName } from './marked-name';

const MARKS = signal({ ...NO_FLEET_MARKS, graph: new Map([['gr_1', { emoji: '📦', iconUrl: null }]]) });

const meta: Meta<MarkedName> = {
  title: 'Core/Marked name',
  component: MarkedName,
  decorators: [applicationConfig({ providers: [{ provide: FLEET_MARKS, useValue: MARKS }] })],
  args: { owner: 'graph', ownerId: 'gr_1', name: 'adv-dwf' },
};
export default meta;
type Story = StoryObj<MarkedName>;

export const Marked: Story = {};
export const Unmarked: Story = { args: { ownerId: 'gr_2' } };
