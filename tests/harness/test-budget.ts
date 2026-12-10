import { test, type TestInfo } from '@playwright/test';

/** The most of a test's timeout a deadline leaves for what follows its failure — the evidence a caller reads, the teardown. */
const DEADLINE_MARGIN_MS = 5000;

const startedAt = new WeakMap<TestInfo, number>();

/** Records when a test began, for `testDeadline`; Playwright's `TestInfo` does not expose it. The base fixtures call it. */
export function markTestStart(info: TestInfo): void {
  startedAt.set(info, Date.now());
}

/**
 * The wall-clock instant, in epoch milliseconds, at which the running test's own timeout budget less a margin runs out,
 * or `undefined` outside a test, for a test without a timeout, or for one whose start was not marked.
 */
export function testDeadline(): number | undefined {
  let info: TestInfo;
  try {
    info = test.info();
  } catch {
    return undefined; // not inside a test
  }
  const start = startedAt.get(info);
  if (info.timeout <= 0 || start === undefined) return undefined;
  return start + info.timeout - Math.min(DEADLINE_MARGIN_MS, info.timeout / 4);
}
