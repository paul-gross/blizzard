import { signal } from '@angular/core';
import { provideRouter, withDisabledInitialNavigation } from '@angular/router';
import { applicationConfig, componentWrapperDecorator, type Meta, type StoryObj } from '@storybook/angular-vite';
import { fn } from 'storybook/test';

import type { Membership } from '../../core/auth/session.domain';
import type { LensChoice } from './project-lens.model';
import { SideNav } from './side-nav';
import { SideNavState } from './side-nav-state';

const TENANTS = [
  { tenant_id: 'ten_acme', name: 'Acme', role: 'admin', permissions: [] },
  { tenant_id: 'ten_globex', name: 'Globex Interplanetary', role: 'guest', permissions: [] },
] as unknown as readonly Membership[];

const CHOICES: readonly LensChoice[] = [
  { slug: null, label: 'All', color: null },
  { slug: 'blizzard', label: 'blizzard', color: '#5b8def' },
  { slug: 'winter', label: 'winter', color: '#4cc9a4' },
];

/** `App` declares the shell geometry the sidebar sizes itself by. */
const SHELL_GEOMETRY = '--side-nav-width: 216px; --side-nav-rail-width: 56px; --shell-bar-height: 48px; height: 640px; display: flex';

const railState = (collapsed: boolean) =>
  applicationConfig({ providers: [{ provide: SideNavState, useValue: { collapsed: signal(collapsed), toggle: fn() } }] });

const meta: Meta<SideNav> = {
  title: 'Hub shell/Side nav',
  component: SideNav,
  decorators: [
    applicationConfig({ providers: [provideRouter([], withDisabledInitialNavigation())] }),
    componentWrapperDecorator((story) => `<div style="${SHELL_GEOMETRY}">${story}</div>`),
  ],
  args: {
    memberships: TENANTS,
    tenantId: 'ten_acme',
    access: { setup: true, hubSettings: true, members: true },
    lensChoices: CHOICES,
    lensCurrent: 'blizzard',
    lensChoose: fn(),
    tenantChoose: fn(),
  },
};
export default meta;

type Story = StoryObj<SideNav>;

export const Expanded: Story = { decorators: [railState(false)] };
export const Collapsed: Story = { decorators: [railState(true)] };
export const OneTenantNoSetup: Story = {
  decorators: [railState(false)],
  args: { memberships: TENANTS.slice(0, 1), access: { setup: false, hubSettings: false, members: false }, lensCurrent: null },
};
