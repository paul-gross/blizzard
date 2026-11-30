import { moduleMetadata, type Meta, type StoryObj } from '@storybook/angular-vite';
import type { Urgency } from 'fleet/core';

import { ChoreFormStoryHost } from './chore-form.story-host';

const meta: Meta = {
  title: 'Hub garden/Chore form',
  decorators: [moduleMetadata({ imports: [ChoreFormStoryHost] })],
};
export default meta;

type Story = StoryObj;

const host = (attrs: string): Story => ({
  render: (args) => ({ props: args, template: `<app-story-chore-form ${attrs} />` }),
});

const NIGHTLY = { key: 'nightly', routine: 'nightly', scopesMode: 'chosen' as const, scopes: ['web', 'hub'], mode: 'delta', promote: false, note: 'docs only' };
const URGENT = { id: 'u', slug: 'urgent', name: 'Urgent', default: false, retired: false } as Urgency;

export const Edit: Story = { ...host('[draft]="draft" [scopeOptions]="scopeOptions"'), args: { draft: NIGHTLY, scopeOptions: ['web', 'hub', 'docs'] } };
export const AllScopes: Story = { ...host('[draft]="draft"'), args: { draft: { ...NIGHTLY, scopesMode: 'all', scopes: [] } } };
export const NoLinkedScopes: Story = { ...host('[draft]="draft" scopesState="empty"'), args: { draft: { ...NIGHTLY, scopes: [] } } };
export const ScopesLoading: Story = { ...host('[draft]="draft" scopesState="loading"'), args: { draft: { ...NIGHTLY, scopes: [] } } };
export const ScopesUnavailable: Story = { ...host('[draft]="draft" scopesState="error"'), args: { draft: NIGHTLY } };
export const EditPhone: Story = { ...Edit, globals: { viewport: { value: 'phone-sm', isRotated: false } } };
export const UnknownMode: Story = {
  ...host('[draft]="draft" heldMode="sampled"'),
  args: { draft: { ...NIGHTLY, mode: 'sampled' } },
};
export const ExplicitUrgency: Story = {
  ...host('[draft]="draft" [urgencies]="urgencies"'),
  args: { draft: { ...NIGHTLY, urgency: 'urgent' }, urgencies: [URGENT] },
};
export const RuleErrors: Story = {
  ...host('[draft]="draft" [touched]="true"'),
  args: { draft: { ...NIGHTLY, routine: '', scopes: [] } },
};
export const RuleErrorsPhone: Story = { ...RuleErrors, globals: { viewport: { value: 'phone', isRotated: false } } };
export const Conflict: Story = {
  ...host('[draft]="draft" formError="the cadence changed since it was read"'),
  args: { draft: NIGHTLY },
};
