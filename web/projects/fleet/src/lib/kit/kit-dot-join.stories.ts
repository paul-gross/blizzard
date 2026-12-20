import type { Meta, StoryObj } from '@storybook/angular-vite';

import { KitDotJoin, KitJoinPart } from './kit-dot-join';

const longLocus = 'web/projects/hub/src/app/gardening/routines/routine-panel/routine-panel-recent-runs.css';

const meta: Meta<KitDotJoin> = {
  title: 'Kit/Dot join',
  component: KitDotJoin,
  render: (args) => ({
    props: args,
    moduleMetadata: { imports: [KitJoinPart] },
    template: `
      <fleet-kit-dot-join>
        <ng-template fleetKitJoinPart>run-0412</ng-template>
        <ng-template fleetKitJoinPart>3 days ago</ng-template>
        <ng-template fleetKitJoinPart>2 findings</ng-template>
      </fleet-kit-dot-join>`,
  }),
};
export default meta;

type Story = StoryObj<KitDotJoin>;

export const Several: Story = {};
export const One: Story = {
  render: (args) => ({
    props: args,
    moduleMetadata: { imports: [KitJoinPart] },
    template: `<fleet-kit-dot-join><ng-template fleetKitJoinPart>run-0412</ng-template></fleet-kit-dot-join>`,
  }),
};
export const Conditional: Story = {
  render: (args) => ({
    props: { ...args, kept: false },
    moduleMetadata: { imports: [KitJoinPart] },
    template: `
      <fleet-kit-dot-join>
        <ng-template fleetKitJoinPart>run-0412</ng-template>
        @if (kept) {
          <ng-template fleetKitJoinPart>kept by prune-findings</ng-template>
        }
        <ng-template fleetKitJoinPart>clean</ng-template>
      </fleet-kit-dot-join>`,
  }),
};
export const LongPart: Story = {
  render: (args) => ({
    props: { ...args, longLocus },
    moduleMetadata: { imports: [KitJoinPart] },
    template: `
      <fleet-kit-dot-join style="max-width: 280px">
        <ng-template fleetKitJoinPart>{{ longLocus }}</ng-template>
        <ng-template fleetKitJoinPart>line 42</ng-template>
      </fleet-kit-dot-join>`,
  }),
};
export const ThroughParts: Story = {
  render: (args) => ({
    props: args,
    moduleMetadata: { imports: [KitJoinPart] },
    template: `
      <ng-template #a>passed</ng-template>
      <ng-template #b>through parts</ng-template>
      <fleet-kit-dot-join [parts]="[a, b]" />`,
  }),
};
export const Wrapping: Story = {
  globals: { viewport: { value: 'phone-sm', isRotated: false } },
  render: (args) => ({
    props: args,
    moduleMetadata: { imports: [KitJoinPart] },
    template: `
      <fleet-kit-dot-join style="max-width: 200px">
        <ng-template fleetKitJoinPart>amd-9950x</ng-template>
        <ng-template fleetKitJoinPart>blizzard-workspace</ng-template>
        <ng-template fleetKitJoinPart>bz5</ng-template>
        <ng-template fleetKitJoinPart>2 runners</ng-template>
        <ng-template fleetKitJoinPart>last seen 4 minutes ago</ng-template>
      </fleet-kit-dot-join>`,
  }),
};
export const OneLine: Story = {
  args: { oneLine: true },
  render: (args) => ({
    props: { ...args, longLocus },
    moduleMetadata: { imports: [KitJoinPart] },
    template: `
      <fleet-kit-dot-join [oneLine]="oneLine" style="max-width: 280px">
        <ng-template fleetKitJoinPart><span style="min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap">{{ longLocus }}</span></ng-template>
        <ng-template fleetKitJoinPart><span style="flex: none">line 42</span></ng-template>
      </fleet-kit-dot-join>`,
  }),
};
