import { fromBounceView } from 'fleet/chunk-page';
import { bounceView } from 'fleet/testing';

import { deliveryFailureLabel } from './delivery-failure-label.model';

describe('deliveryFailureLabel', () => {
  it.each([
    ['conflict', 'merge conflict'],
    ['inherited-failure', 'existing check failures'],
    ['poll-timeout', 'timed out'],
    ['failure', 'delivery failed'],
    [null, 'delivery failed'],
  ] as const)('labels structured value %s as %s', (value, label) => {
    expect(deliveryFailureLabel(value)).toBe(label);
  });

  it.each(['checks', 'master-moved', 'checks timed out'])('labels the unknown value %s as its raw word', (raw) => {
    expect(deliveryFailureLabel({ kind: 'unknown', raw })).toBe(raw);
  });

  it('labels a cause the wire sends outside the vocabulary as its raw word, from the translator on', () => {
    const bounce = fromBounceView(bounceView({ cause: 'checks' as never }));
    expect(deliveryFailureLabel(bounce.cause)).toBe('checks');
  });
});
