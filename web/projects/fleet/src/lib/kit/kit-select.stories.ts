import { JsonPipe } from '@angular/common';
import { Component, input, signal } from '@angular/core';
import { FormField, disabled, form } from '@angular/forms/signals';
import { moduleMetadata, type Meta, type StoryObj } from '@storybook/angular-vite';
import { fn } from 'storybook/test';

import type { KitChipOption } from './kit-chips';
import { KitField } from './kit-field';
import { KitSelect, type KitSelectOption } from './kit-select';

const OPTIONS: readonly KitChipOption[] = [
  { value: 'all', label: 'All routines' },
  { value: 'gardening', label: 'Gardening' },
  { value: 'release', label: 'Release' },
  { value: 'retro', label: 'Retrospective analysis' },
];

const MANY: readonly KitChipOption[] = Array.from({ length: 40 }, (_, i) => ({
  value: `routine-${i}`,
  label: `Routine ${i + 1}`,
}));

/** Form-bound stories render through this host: `form()` needs an injection context; the readout shows the field. */
@Component({
  selector: 'fleet-story-select-form',
  imports: [FormField, KitSelect, JsonPipe],
  templateUrl: './kit-select.form-story.html',
})
class SelectFormHost {
  readonly options = [
    { value: 'a', label: 'Alpha' },
    { value: 'b', label: 'Beta' },
    { value: 'c', label: 'Gamma' },
  ];
  readonly locked = input(false);
  readonly f = form(signal('b'), (p) => disabled(p, () => this.locked()));
}

@Component({
  selector: 'fleet-story-select-field',
  imports: [FormField, KitField, KitSelect],
  templateUrl: './kit-select.field-story.html',
})
class SelectFieldHost {
  readonly options = OPTIONS;
  readonly f = form(signal('gardening'));
}

const meta: Meta<KitSelect> = {
  title: 'Kit/Select',
  component: KitSelect,
  args: {
    options: OPTIONS,
    value: 'gardening',
    disabled: false,
    wrapOptions: false,
    size: 'default',
    ariaLabel: 'Routine',
    label: null,
    testid: null,
    valueChange: fn(),
    touch: fn(),
  },
  argTypes: { size: { control: 'inline-radio', options: ['default', 'large'] } },
  render: (args) => ({
    props: args,
    template: `<fleet-kit-select [size]="size" [options]="options" [value]="value" [disabled]="disabled" [wrapOptions]="wrapOptions" [ariaLabel]="ariaLabel" [label]="label" [testid]="testid" (valueChange)="valueChange($event)" (touch)="touch()" />`,
  }),
};
export default meta;

type Story = StoryObj<KitSelect>;

export const WithSelection: Story = {};
export const WithLabelPrefix: Story = { args: { label: 'Routine' } };
/** The tall trigger beside body prose, held to a floor width by `--kit-select-min-width`. */
export const Large: Story = {
  args: { size: 'large' },
  render: (args) => ({
    props: args,
    template: `<fleet-kit-select style="--kit-select-min-width: 7rem" [size]="size" [options]="options" [value]="value" [disabled]="disabled" [ariaLabel]="ariaLabel" [testid]="testid" (valueChange)="valueChange($event)" (touch)="touch()" />`,
  }),
};
export const NoSelection: Story = { args: { value: '' } };
export const Disabled: Story = { args: { disabled: true } };
export const LongValueTruncating: Story = {
  args: {
    options: [
      ...OPTIONS,
      {
        value: 'long',
        label:
          'A routine whose name runs well past the width the trigger is given here',
      },
    ],
    value: 'long',
  },
  render: (args) => ({
    props: args,
    template: `
      <div style="width: 180px">
        <fleet-kit-select [options]="options" [value]="value" [disabled]="disabled" [wrapOptions]="wrapOptions" [ariaLabel]="ariaLabel" [label]="label" [testid]="testid" (valueChange)="valueChange($event)" (touch)="touch()" />
      </div>`,
  }),
};
/** Open the popup to see long labels wrap within the viewport. */
export const WrappedOptions: Story = {
  args: {
    wrapOptions: true,
    options: [
      { value: 'short', label: 'Short option' },
      { value: 'long', label: 'A routine with a long name that needs to remain readable in the popup at narrow widths' },
      { value: 'unbroken', label: 'an-extremely-long-unbroken-option-name-that-must-also-remain-readable-within-the-viewport' },
    ],
    value: 'long',
  },
};
export const WrappedOptionsPhone: Story = {
  ...WrappedOptions,
  globals: { viewport: { value: 'phone', isRotated: false } },
};
export const WrappedOptionsPhoneSmall: Story = {
  ...WrappedOptions,
  globals: { viewport: { value: 'phone-sm', isRotated: false } },
};
/** Open the list by hand: forty options scroll inside the popup. */
export const ManyOptions: Story = {
  args: { options: MANY, value: 'routine-7' },
};

const formBound = (locked: boolean): Story => ({
  decorators: [moduleMetadata({ imports: [SelectFormHost] })],
  render: () => ({ template: `<fleet-story-select-form [locked]="${locked}" />` }),
});
/** Bound to a field: edit it and the readout follows; leave it and touched flips. */
export const FormBound: Story = formBound(false);
/** A schema `disabled()` rule on the field disables the native control. */
export const FormBoundDisabledByRule: Story = formBound(true);

const SWATCHED: readonly KitSelectOption[] = [
  { value: 'all', label: 'All routines' },
  { value: 'a-gardening', label: 'Gardening', swatchColor: 'amber', swatchLabel: 'Project One' },
  { value: 'b-gardening', label: 'Gardening', swatchColor: 'cyan', swatchLabel: 'Project Two' },
  { value: 'c-release', label: 'Release', swatchColor: '#cc6699', swatchLabel: 'Project Three' },
];
/** Options carrying a project swatch: open the list to see each, and the chosen one on the trigger. */
export const SwatchedOptions: Story = {
  args: { options: SWATCHED, value: 'b-gardening' },
};

/** Inside a field with no `ariaLabel`: the field label names the trigger (with its selection) and the listbox. */
export const InAField: Story = {
  decorators: [moduleMetadata({ imports: [SelectFieldHost] })],
  render: () => ({ template: `<fleet-story-select-field />` }),
};
