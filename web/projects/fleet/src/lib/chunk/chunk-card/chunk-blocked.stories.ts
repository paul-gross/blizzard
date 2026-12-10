import type { Meta, StoryObj } from '@storybook/angular-vite';

import { ChunkBlocked } from './chunk-blocked';

const meta: Meta<ChunkBlocked> = {
  title: 'Chunk/ChunkBlocked',
  component: ChunkBlocked,
  args: { blocked: { label: 'C-NGDA', counted: false, title: 'ch_01M7KSQP45FAZ2X7ZVV0AMNGDA', state: 'running' } },
};
export default meta;
type Story = StoryObj<ChunkBlocked>;

/** One blocker, its state beside it. */
export const SingleRefWithState: Story = {};

/** One blocker whose state this board does not know. */
export const SingleRefNoState: Story = { args: { blocked: { label: 'C-NGDA', counted: false, title: 'ch_01M7KSQP45FAZ2X7ZVV0AMNGDA', state: null } } };

/** Several unmet prerequisites, counted in bold. */
export const Count: Story = { args: { blocked: { label: '3 chunks', counted: true, title: 'ch_01M7KSQP45FAZ2X7ZVV0AMNGDA', state: null } } };

/** No label to name: the phrase reads `blocked` alone. */
export const EmptyLabel: Story = { args: { blocked: { label: '', counted: false, title: '', state: null } } };

/** A ref too long for the width clips with an ellipsis. */
export const OverflowingRef: Story = {
  globals: { viewport: { value: 'phone-sm' } },
  args: { blocked: { label: 'a-very-long-blocker-reference-that-exceeds-a-phone-width', counted: false, title: 'long', state: 'running' } },
};
