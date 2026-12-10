import { defineConfig } from 'vitest/config';

/** Layered into every project's own config via the `test` builder's `runnerConfig`
 * option (angular/angular-cli#32832 — see `vitest-global-teardown.ts` for why).
 * `setupFiles` appends to the builder's own: see `vitest-setup.ts` for why every
 * project needs the storage reset it installs. */
export default defineConfig({
  test: {
    // The shell sweep drives real pointer hover and keyboard focus, which a page left over from an
    // earlier spec file can spoil (the builder defaults to `isolate: false`): each file gets a fresh page.
    // `scripts/shell-sweep.js` sets the variable; every other `ng test` run keeps the builder's default.
    ...(process.env['SHELL_SWEEP_ISOLATE'] ? { isolate: true } : {}),
    globalSetup: ['./vitest-global-teardown.ts'],
    setupFiles: ['./vitest-setup.ts'],
  },
});
