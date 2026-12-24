import { signal } from '@angular/core';
import { applicationConfig, type Meta, type StoryObj } from '@storybook/angular-vite';

import { FLEET_MARKS, NO_FLEET_MARKS } from './fleet-marks';
import { MarkedNames } from './marked-names';

const ICON =
  'data:image/svg+xml,%3Csvg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"%3E%3Ccircle cx="10" cy="10" r="8" fill="%2345c4a0"/%3E%3C/svg%3E';

const MARKS = signal({
  ...NO_FLEET_MARKS,
  graph: new Map([['gr_1', { emoji: '📦', iconUrl: null }]]),
  node: new Map([['nd_1', { emoji: null, iconUrl: ICON }]]),
  runner: new Map([['rn_1', { emoji: '🤖', iconUrl: null }]]),
  runnerHost: new Map([['rn_1', { emoji: '🏠', iconUrl: null }]]),
});

const step = (graph: string, node: string, runner: string) => [
  { text: 'adv-dwf', of: { owner: 'graph' as const, id: graph } },
  { text: '/' },
  { text: 'pre-release', of: { owner: 'node' as const, id: node } },
  { text: ' · ' },
  { text: 'xps', of: { owner: 'runnerHost' as const, id: runner } },
  { text: '/' },
  { text: 'r-claude', of: { owner: 'runner' as const, id: runner } },
];

const meta: Meta<MarkedNames> = {
  title: 'Core/Marked names',
  component: MarkedNames,
  decorators: [applicationConfig({ providers: [{ provide: FLEET_MARKS, useValue: MARKS }] })],
  args: { parts: step('gr_1', 'nd_1', 'rn_1'), beside: false },
};
export default meta;
type Story = StoryObj<MarkedNames>;

/** A card's step line with all four marks, one of them an image. */
export const AllMarked: Story = {};
/** An unmarked name stays text, whatever the names around it carry. */
export const SomeMarked: Story = { args: { parts: step('gr_1', 'nd_2', 'rn_1') } };
export const NoneMarked: Story = { args: { parts: step('gr_2', 'nd_2', 'rn_2') } };
export const Beside: Story = { args: { beside: true } };
