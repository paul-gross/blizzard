import { provideRouter } from '@angular/router';
import { applicationConfig, type Meta, type StoryObj } from '@storybook/angular-vite';

import { LocalAsksView } from './app-asks-view';

const meta: Meta<LocalAsksView> = {
  title: 'Runner/Questions',
  component: LocalAsksView,
  decorators: [applicationConfig({ providers: [provideRouter([])] })],
  args: { rows: [
    { questionId: 'q1', runner: 'r-claude', chunkRef: 'C-123', chunkId: 'ch_123', askedFor: '2m', question: 'Should I proceed with the migration?' },
    { questionId: 'q2', runner: 'r-codex', chunkRef: 'C-456', chunkId: 'ch_456', askedFor: '5m', question: 'Which option should I use?\nThe existing configuration differs.' },
  ] },
};
export default meta;
type Story = StoryObj<LocalAsksView>;
export const Questions: Story = {};
export const OneQuestion: Story = {
  args: { rows: [{ questionId: 'q1', runner: 'r-claude', chunkRef: 'C-123', chunkId: 'ch_123', askedFor: '2m', question: 'Should I proceed with the migration?' }] },
};
export const Phone: Story = { globals: { viewport: { value: 'phone', isRotated: false } } };
export const PhoneSm: Story = { globals: { viewport: { value: 'phone-sm', isRotated: false } } };
