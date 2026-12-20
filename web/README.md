# blizzard frontend (`web/`)

The Angular workspace for blizzard's two web apps. One workspace, two application entrypoints, one shared library:

| Project  | Kind    | What it is                                                                                                                                                                    |
| -------- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `hub`    | app     | The mission-control board app. Renders the shared board shell; served by `winter-fleet hub host`.                                                                             |
| `runner` | app     | The machine-local panel app. Its panel, chunk list, dock, and status feature folders live here. Served by `winter-fleet runner host`.                                         |
| `fleet`  | library | Shared fleet layer: the design tokens, the mission-control board shell, the hand-rolled SSE transport, the health read, and the generated API clients. Composed by both apps. |

Placement is by who serves the code: `fleet` holds only what both apps reach, and app-local code (pages, queries,
components together) lives in its own app. The structural gate's placement sweep enforces it.

Both apps build as **client-rendered SPAs** (no SSR, no Node at runtime) whose output is embedded in the one wheel under
`src/winter_fleet/static/{hub,runner}` and served by the daemons alongside `/api`. Change detection is **zoneless** from
day one; component state is signals; server reads go through **TanStack Query**; there is **no Angular Material, no
Tailwind, no chart library, and no prettier** (eslint owns formatting).

## Scripts

`package.json` scripts are exactly what CI invokes:

| Script                    | Command                           | Does                                                                                     |
| ------------------------- | --------------------------------- | ---------------------------------------------------------------------------------------- |
| install                   | `npm ci`                          | Install pinned dependencies.                                                             |
| `npm run lint`            | `ng lint`                         | eslint over every project (no prettier).                                                 |
| `npm run test`            | `ng test …`                       | The vitest unit/component tier, all three projects.                                      |
| `npm run typecheck`       | `npm run build && …`              | Build both apps, then type-check `fleet`'s library and specs (`typecheck:fleet`).        |
| `npm run typecheck:fleet` | `tsc --noEmit …`                  | Type-check `fleet`'s library and spec configs, including code no app imports yet.        |
| `npm run build`           | `ng build hub && ng build runner` | Build both apps into `../src/winter_fleet/static/{hub,runner}` for the wheel embed.      |
| `npm run generate:client` | `openapi-ts -f …`                 | Regenerate the two API clients and the stub operation tables.                            |
| `npm run storybook`       | `ng run fleet:storybook …`        | Serve the component workshop.                                                            |
| `npm run storybook:build` | `ng run fleet:build-storybook`    | Build the static workshop into `dist/storybook`.                                         |
| `npm run story-render`    | `tsc --noEmit … && … && node …`   | Type-check the stories, build the workshop, and render every story in headless Chromium. |

`mise.toml` mirrors these as `web-install`, `web-lint`, `web-test`, `web-build`, `web-generate-client`, `web-storybook`,
`web-storybook-build`, `web-story-render`.

## The dev server (`ng serve`)

| Script                 | Serves                        | Needs                                       |
| ---------------------- | ----------------------------- | ------------------------------------------- |
| `npm start`            | the hub board, live-reloading | `BZ_HUB_PORT` — the hub daemon's port       |
| `npm run start:runner` | the runner local panel        | `BZ_RUNNER_PORT` — the runner daemon's port |

The apps request `/api/*` **same-origin** (the generated clients carry an empty baseUrl). Under `winter-fleet hub host`
that works because the daemon serves the built bundle beside its own API. The dev server has no API on its origin, so it
**proxies** `/api` to the daemon — `proxy.conf.hub.js` / `proxy.conf.runner.js`, wired to each app's `serve` target in
`angular.json`. Each app gets its own file because both request the same `/api` prefix but must reach different daemons.

The port is read from the environment rather than pinned, since every feature env binds its own (workspace
`.winter/config.toml`, `[env.feature.vars]`) — a literal would be right in one env and silently wrong in the rest.
**Both scripts fail fast if their port var is unset**, rather than starting a server whose every read 404s:

```text
BZ_HUB_PORT is not set. Run the dev server under `winter service up <env>`, which
injects the env band, or set it explicitly for an ad-hoc client (e.g.
`BZ_HUB_PORT=4582 npm start`).
```

So: run it under `winter service up <env>` (which injects the band), or export the port yourself. The daemons must be up
— the dev server proxies to them, it does not start them.

## The workshop (Storybook)

The workshop shows `fleet`'s parts one state at a time, on the board's own stylesheets, zoneless, with the board's
widths (`phone-sm`, `phone`, `mobile-max`, `desktop`) in its viewport menu. It uses `@storybook/angular-vite` with no
addon; `package.json` owns the version, its configuration lives in `projects/fleet/.storybook/`, and a part's stories
sit beside it in a `*.stories.ts` file.

```sh
npm run storybook
```

It needs no daemon, no seed, and no environment. It serves on `BZ_STORYBOOK_PORT` when the environment sets one, and
otherwise on Storybook's own 6006. `npm run storybook:build` writes the static workshop to `dist/storybook`; it is never
published, deployed, or embedded in the wheel. Stories are for people to open: they are never bundled into either app or
the library, and they assert nothing. The render check holds them: `npm run story-render` type-checks every story,
builds the workshop in development mode, and opens each story in headless Chromium, failing on a story that no longer
compiles or renders. It needs Chromium (`npx playwright install chromium`), and judges that a story renders, never what
it shows. The structural gate's kit-stories sweep holds every kit part to having stories (`npm run structural-gate`).

## The generated API client (`bzh:generated-client`)

The apps never hand-write fetch code. `projects/fleet/src/lib/api/{hub,runner}` is a TypeScript client **generated by
openapi-ts** from the FastAPI-exported OpenAPI specs (`../openapi/hub.openapi.json`, `../openapi/runner.openapi.json`)
and **committed**. Regenerate with `npm run generate:client`; the CI drift check re-exports the specs, regenerates, and
fails on any git diff. Do not edit the generated files, and do not lint them (they are eslint-ignored).

## The design layer (the mission-control aesthetic)

`projects/fleet/src/lib/core/design/` holds two **global** stylesheets — both listed ahead of each app's own in its
build `styles`, because component styles are view-encapsulated and these must reach every component:

| Sheet            | Owns                                                                                               |
| ---------------- | -------------------------------------------------------------------------------------------------- |
| `tokens.css`     | The color and type layer — the `:root` custom-property block.                                      |
| `scrollbars.css` | The board's slim scrollbars, so every scroll container inherits them instead of re-declaring them. |

`tokens.css` is the **single owner** of both layers. Its `--fs-*` type scale is raised ~30% over the values it derives
from, which were sized for a screenshot and read as unusably small on a real display. Views resolve color through
`var(--…)` and size text through `--fs-*` — never a hard-coded hex, and never a bare px. That includes tinting: a
translucent wash is `color-mix(in srgb, var(--bezel) 12%, transparent)`, not a re-typed `rgba(29, 43, 68, 0.12)` —
re-typing a token's channels means retuning the token silently leaves the tint behind on the old hue. Outside
`core/design/` and `kit/`, a stylesheet names no hue token and no colour literal; `web:structural-gate` checks it.
