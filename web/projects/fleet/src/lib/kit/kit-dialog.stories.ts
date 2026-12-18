import type { Meta, StoryObj } from '@storybook/angular-vite';
import { fn } from 'storybook/test';

import { KitDialog } from './kit-dialog';

const meta: Meta<KitDialog> = {
  title: 'Kit/Dialog',
  component: KitDialog,
  args: {
    open: true,
    width: 'narrow',
    ariaLabel: 'Discard draft',
    testid: null,
    dismissOnScrim: false,
    closed: fn(),
  },
  render: (args) => ({
    props: args,
    template: `<fleet-kit-dialog [width]="width" [open]="open" [ariaLabel]="ariaLabel" [testid]="testid" [dismissOnScrim]="dismissOnScrim" (closed)="closed()">
  <span fleetKitDialogHeader>Discard draft?</span>
  <p>The unsaved changes to this chunk will be lost.</p>
  <span fleetKitDialogFooter><button type="button">Keep editing</button> <button type="button">Discard</button></span>
</fleet-kit-dialog>`,
  }),
};
export default meta;

type Story = StoryObj<KitDialog>;

export const Default: Story = {};
export const Form: Story = { args: { width: 'form' } };
export const Wide: Story = { args: { width: 'wide' } };
/** An informational dialog: a click on the scrim outside the panel closes it, as Escape does. */
export const DismissOnScrim: Story = { args: { dismissOnScrim: true, ariaLabel: 'Check result' } };
export const Closed: Story = { args: { open: false } };
export const LongContent: Story = {
  render: (args) => ({
    props: args,
    template: `<fleet-kit-dialog [width]="width" [open]="open" [ariaLabel]="ariaLabel" [testid]="testid" [dismissOnScrim]="dismissOnScrim" (closed)="closed()">
  <span fleetKitDialogHeader>Discard the draft of the chunk awaiting a human answer on a question the plan could not decide?</span>
  <p>The unsaved changes to this chunk will be lost. Its plan, its node history, its escalations and every answer already recorded against it stay as they are; only the text typed into this editor since the last save goes away.</p>
  <p>The unsaved changes to this chunk will be lost. Its plan, its node history, its escalations and every answer already recorded against it stay as they are; only the text typed into this editor since the last save goes away.</p>
  <p>The unsaved changes to this chunk will be lost. Its plan, its node history, its escalations and every answer already recorded against it stay as they are; only the text typed into this editor since the last save goes away.</p>
  <p>The unsaved changes to this chunk will be lost. Its plan, its node history, its escalations and every answer already recorded against it stay as they are; only the text typed into this editor since the last save goes away.</p>
  <span fleetKitDialogFooter><button type="button">Keep editing</button> <button type="button">Discard</button></span>
</fleet-kit-dialog>`,
  }),
};
export const Phone: Story = {
  ...LongContent,
  args: { width: 'wide' },
  globals: { viewport: { value: 'phone', isRotated: false } },
};
export const PhoneSmall: Story = {
  ...LongContent,
  args: { width: 'form' },
  globals: { viewport: { value: 'phone-sm', isRotated: false } },
};
