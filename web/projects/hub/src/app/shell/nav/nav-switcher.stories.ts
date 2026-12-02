import type { Meta, StoryObj } from '@storybook/angular-vite';
import { fn } from 'storybook/test';

import { NavSwitcher } from './nav-switcher';
import type { NavOption } from './nav-switcher.model';

const PROJECTS: readonly NavOption[] = [
  { id: null, label: 'All projects', color: null },
  { id: 'blizzard', label: 'blizzard', color: '#5b8def' },
  { id: 'winter', label: 'winter', color: '#4cc9a4' },
  { id: 'northwind', label: 'Northwind Interplanetary Logistics', color: '#e0a03c' },
];

const TENANTS: readonly NavOption[] = [
  { id: 'ten_acme', label: 'Acme' },
  { id: 'ten_globex', label: 'Globex' },
];

const meta: Meta<NavSwitcher> = {
  title: 'Hub shell/Nav switcher',
  component: NavSwitcher,
  render: (args) => ({
    props: args,
    template: `
      <div style="width: 196px">
        <app-nav-switcher [options]="options" [currentId]="currentId" [compact]="compact" [filterable]="filterable"
          [label]="label" [heading]="heading" [mark]="mark" [locked]="locked" [testid]="testid"
          [optionTestid]="optionTestid" (choose)="choose($event)" />
      </div>`,
  }),
  args: {
    options: PROJECTS,
    currentId: 'blizzard',
    compact: false,
    filterable: true,
    label: 'Project',
    heading: null,
    mark: 'swatch',
    locked: false,
    testid: 'project-switcher',
    optionTestid: 'project-lens-',
    choose: fn(),
  },
};
export default meta;

type Story = StoryObj<NavSwitcher>;

export const Project: Story = {};
export const ProjectOnAll: Story = { args: { currentId: null } };
export const Compact: Story = { args: { compact: true } };
export const Tenant: Story = {
  args: { options: TENANTS, currentId: 'ten_acme', filterable: false, label: 'Tenant', heading: 'Tenants', mark: 'initial', testid: 'tenant-switcher', optionTestid: 'tenant-option-' },
};
export const TenantLocked: Story = { args: { ...Tenant.args, options: TENANTS.slice(0, 1), locked: true } };
