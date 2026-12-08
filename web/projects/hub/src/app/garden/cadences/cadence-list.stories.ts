import type { Meta, StoryObj } from '@storybook/angular-vite';
import { openUnknown } from 'fleet/core';
import { fn } from 'storybook/test';

import { gardenCadence, gardenCadenceAttention, gardenChore } from '../core/cadence.builders';

import { FleetCadenceList } from './cadence-list';
import { cadenceRows } from './gardening-cadences-page.model';

const ROWS = cadenceRows([
  gardenCadence({
    slug: 'evening',
    name: 'Evening sweep',
    chores: [gardenChore(), gardenChore({ id: 'chr_2', key: 'docs' })],
  }),
  gardenCadence({
    slug: 'weekly-deep-review-of-every-scope-the-project-keeps',
    name: 'A weekly deep review of every scope the project keeps, named at length',
    schedule: { cron: '30 4 * * 1', zone: 'America/Argentina/ComodRivadavia' },
    spacingMinutes: 90,
    anchor: 'finished',
    chores: [gardenChore({ mode: openUnknown('sampled') })],
    attention: [gardenCadenceAttention(), gardenCadenceAttention({ scope: 'other' })],
  }),
  gardenCadence({ slug: 'paused', retired: true, nextMoments: [], schedule: null, chores: [gardenChore()] }),
], false, () => null);

const meta: Meta<FleetCadenceList> = {
  title: 'Hub garden/Cadence list',
  component: FleetCadenceList,
  args: { rows: ROWS, state: 'ready', selectedKey: 'evening', cadencePick: fn() },
};
export default meta;

type Story = StoryObj<FleetCadenceList>;

export const Listed: Story = {};
export const Phone: Story = { globals: { viewport: { value: 'phone', isRotated: false } } };
export const PhoneSmall: Story = { globals: { viewport: { value: 'phone-sm', isRotated: false } } };
/** On All with several projects: each row carries its project's swatch and tint. */
export const ProjectMarked: Story = {
  args: {
    rows: ROWS.map((row, i) => ({
      ...row,
      project: i % 2 === 0 ? { color: 'amber', name: 'Platform' } : { color: '#7a5cff', name: 'Documentation' },
    })),
  },
};
export const Loading: Story = { args: { rows: [], state: 'loading' } };
export const Empty: Story = { args: { rows: [], state: 'empty' } };
export const Failed: Story = { args: { rows: [], state: 'error' } };
