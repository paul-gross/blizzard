import type { StorybookConfig } from '@storybook/angular-vite';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { mergeConfig, type Plugin } from 'vite';

const config: StorybookConfig = {
  framework: '@storybook/angular-vite',
  // Angular Vite enables this service by default. Its remote story-docs
  // extraction can fail during direct iframe navigation.
  features: { docgenServer: false },
  stories: ['../src/lib/**/*.stories.ts', '../../hub/src/app/core/config-history/*.stories.ts', '../../hub/src/app/setup/*.stories.ts', '../../hub/src/app/setup/projects/*.stories.ts', '../../hub/src/app/settings/members/**/*.stories.ts', '../../hub/src/app/setup/credentials/**/*.stories.ts', '../../hub/src/app/board/**/*.stories.ts', '../../hub/src/app/shell/**/*.stories.ts', '../../hub/src/app/garden/*.stories.ts', '../../hub/src/app/garden/cadences/**/*.stories.ts', '../../hub/src/app/garden/proposals/**/*.stories.ts', '../../hub/src/app/garden/routines/**/*.stories.ts', '../../hub/src/app/garden/runs/**/*.stories.ts', '../../hub/src/app/garden/scopes/**/*.stories.ts', '../../hub/src/app/runners/**/*.stories.ts', '../../runner/src/app/board/rail/**/*.stories.ts', '../../runner/src/app/asks/**/*.stories.ts', '../../runner/src/app/host/**/*.stories.ts', '../../runner/src/app/runners/**/*.stories.ts', '../../runner/src/app/settings/**/*.stories.ts'],
  // Vite does not read `tsconfig.json`'s `paths`, so the entries a story imports a value from are
  // aliased here to the files the tsconfig maps them to: `fleet/testing`, the spec-support barrel
  // stories draw their data from, `fleet/core`, whose `openUnknown` builds an unknown vocabulary
  // member, and `fleet/kit`, used by composed stories. Each pattern is anchored, so it never claims a longer entry path.
  // The static build runs in Vite's production mode, which folds `ngDevMode` to false and strips
  // the messages Angular logs only in development mode, such as a story template binding an
  // input its part does not have. The render check relies on those messages, so the build runs
  // in development mode.
  viteFinal: (viteConfig) =>
    mergeConfig(viteConfig, {
      mode: 'development',
      resolve: {
        alias: [
          { find: /^fleet\/testing$/, replacement: fileURLToPath(new URL('../src/lib/testing/public-api.ts', import.meta.url)) },
          { find: /^fleet\/core$/, replacement: fileURLToPath(new URL('../src/entries/core.ts', import.meta.url)) },
          { find: /^fleet\/kit$/, replacement: fileURLToPath(new URL('../src/entries/kit.ts', import.meta.url)) },
        ],
      },
      // The mocker entry is emitted by static builds; serve its source in development as well.
      plugins: [{
        name: 'storybook-mocker-dev-entry',
        enforce: 'pre',
        configureServer(server) {
          server.middlewares.use('/vite-inject-mocker-entry.js', (_request, response, next) => {
            try {
              const path = fileURLToPath(import.meta.resolve('storybook/internal/mocking-utils/mocker-runtime'));
              response.setHeader('Content-Type', 'text/javascript');
              response.end(readFileSync(path));
            } catch (error) {
              next(error);
            }
          });
        },
      } satisfies Plugin],
    }),
};
export default config;
