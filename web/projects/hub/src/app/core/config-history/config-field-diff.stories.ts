import type { Meta, StoryObj } from '@storybook/angular-vite';

import { ConfigFieldDiff } from './config-field-diff';

const meta: Meta<ConfigFieldDiff> = {
  title: 'Hub config history/Field diff',
  component: ConfigFieldDiff,
  args: {
    rows: [
      { field: 'base_branch', old: 'master', new: 'main' },
      { field: 'web_base', old: '—', new: 'https://github.com' },
    ],
    created: false,
  },
};
export default meta;

type Story = StoryObj<ConfigFieldDiff>;

export const Changed: Story = {};
export const Created: Story = { args: { created: true } };
export const LongValues: Story = {
  args: {
    rows: [
      { field: 'subscription_slot_cap', old: '["a-long-unbroken-value-that-must-wrap-inside-its-column"]', new: '["another-long-unbroken-value-that-must-wrap-inside-its-column"]' },
      { field: 'description', old: 'A sentence long enough to wrap onto a second line on a phone.', new: 'A different sentence, also long enough to wrap.' },
    ],
  },
};
export const LongValuesPhone: Story = { ...LongValues, globals: { viewport: { value: 'phone', isRotated: false } } };
