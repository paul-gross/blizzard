import type { Meta, StoryObj } from '@storybook/angular-vite';
import { ProjectOverviewCard } from './project-overview-card';

const meta: Meta<ProjectOverviewCard> = {
  title: 'Hub setup/Project overview card', component: ProjectOverviewCard,
  args: { heading: 'Serving runners', testid: 'runners', none: 'No runners', lines: [
    { name: 'build-box', detail: '3 agents' },
    { name: 'workstation-with-an-exceptionally-long-unbroken-operator-chosen-name', detail: 'workspace-with-an-equally-long-unbroken-name' },
  ] },
};
export default meta;
type Story = StoryObj<ProjectOverviewCard>;
export const Rows: Story = {};
export const Phone: Story = { globals: { viewport: { value: 'phone', isRotated: false } } };
export const PhoneSmall: Story = { globals: { viewport: { value: 'phone-sm', isRotated: false } } };
