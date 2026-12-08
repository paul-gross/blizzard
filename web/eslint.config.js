// @ts-check
const eslint = require("@eslint/js");
const { defineConfig } = require("eslint/config");
const tseslint = require("typescript-eslint");
const angular = require("angular-eslint");
const fleetRoot = require("./eslint.fleet-root.js");
const openUnknown = require("./eslint.open-unknown.js");

// No frontend code reads the wall clock implicitly (`bzh:frontend-formatters`): a time
// helper takes `now` from `injectNowSignal` (a display that must advance) or
// `FLEET_CLOCK` (a single reading). Both live in `fleet/lib/core/now-signal/`, the one
// place exempt from this ban.
const CLOCK_MESSAGE =
  "Read the clock through `injectNowSignal` (a ticking display) or `FLEET_CLOCK` (a single reading), never a raw `Date.now()` / zero-arg `new Date()`.";
// The headless Aria primitives sit behind the kit (`bzh:frontend-kit-floor`): only
// `fleet/src/lib/kit/` imports `@angular/aria` or a subpath of it. Flat config replaces
// a rule's options per matching block, so every suffix block below that sets
// `no-restricted-imports` restates this pattern alongside its own.
const ARIA_PATTERN = {
  group: ["@angular/aria", "@angular/aria/*"],
  message: "Only the kit (`fleet/src/lib/kit/`) imports `@angular/aria`: compose the kit primitive instead.",
};
const PURE_PATTERN = (concept) => ({
  group: ["@angular/*", "@tanstack/*"],
  message: `A ${concept} is pure: move the Angular or query-library code to its container or component.`,
});

const CLOCK_SELECTORS = [
  { selector: "NewExpression[callee.name='Date'][arguments.length=0]", message: CLOCK_MESSAGE },
  { selector: "CallExpression[callee.object.name='Date'][callee.property.name='now']", message: CLOCK_MESSAGE },
];

module.exports = defineConfig([
  ...fleetRoot,
  ...openUnknown,
  {
    files: ["**/*.ts"],
    extends: [
      eslint.configs.recommended,
      tseslint.configs.recommended,
      tseslint.configs.stylistic,
      angular.configs.tsRecommended,
    ],
    processor: angular.processInlineTemplates,
    rules: {
      "@angular-eslint/directive-selector": [
        "error",
        {
          type: "attribute",
          prefix: "app",
          style: "camelCase",
        },
      ],
      "@angular-eslint/component-selector": [
        "error",
        {
          type: "element",
          prefix: "app",
          style: "kebab-case",
        },
      ],
      // Application components must keep their template and styles in sibling
      // .html/.css files, not inline in the decorator. 0 means no inline
      // declaration of any length is allowed.
      "@angular-eslint/component-max-inline-declarations": [
        "error",
        { template: 0, styles: 0, animations: 0 },
      ],
      // The ~400-line cap, moved here from `web/scripts/structural-gate.js`'s own walk.
      // No architecture doc declares the number itself — in practice the files it has
      // caught were also blizzard-context bzh:frontend-container-presentational splits
      // (an oversized component is often evidence of merged container/presentational
      // concerns), but the cap now reaches every `.ts` file this config sees, not only
      // components. Not a byte-for-byte port either: eslint's own `max-lines` counts
      // real lines the way `wc -l` does, one lower than structural-gate's
      // `source.split('\n').length` for any file ending in the usual trailing newline
      // — a file at exactly 400 real lines that used to fail now passes.
      "max-lines": ["error", { max: 400, skipBlankLines: false, skipComments: false }],
      // A newer server may send a value the generated client does not list
      // (`bzh:frontend-open-vocabulary`), so no switch may assume its cases are the whole
      // vocabulary. Lint is not type-aware, so the rule holds every switch, not only one
      // over a wire value; `web/scripts/structural-gate.js` holds the templates' `@switch`.
      // The comment pattern matches nothing, so no `// no default` comment stands in for one.
      "default-case": ["error", { commentPattern: "^(?!)$" }],
    },
  },
  // Spec files declare inline @Component test-host fixtures — test scaffolding,
  // not application components — so they're exempt from the inline-declarations ban.
  // Specs also run well past 400 lines by nature (one `it` per case); 800 is a
  // runaway guard against a spec growing unbounded, not design pressure.
  {
    files: ["**/*.spec.ts"],
    rules: {
      "@angular-eslint/component-max-inline-declarations": "off",
      "max-lines": ["error", { max: 800, skipBlankLines: false, skipComments: false }],
    },
  },
  {
    files: ["projects/**/*.ts"],
    ignores: ["**/*.spec.ts", "projects/fleet/src/lib/core/now-signal/**"],
    rules: {
      "no-restricted-syntax": ["error", ...CLOCK_SELECTORS],
    },
  },
  // A `*.model.ts` is pure (`bzh:frontend-containers-compose`): no Angular and no query
  // library, not even a type, so a model never holds a framework object and its spec needs
  // no TestBed. The glob carries no `projects/` prefix because each project's config is
  // read from its own directory; no project config restates this rule, since flat config
  // replaces a rule's options per matching block. `web/scripts/model-imports-lint-probe.js`
  // proves it under each project's config.
  // Every `.ts` outside the kit refuses `@angular/aria`. Each project reads this config
  // from its own directory, so the kit's ignore names both its fleet-relative and
  // web-relative paths.
  {
    files: ["**/*.ts"],
    ignores: ["**/src/lib/kit/**/*.ts", "src/lib/kit/**/*.ts"],
    rules: {
      "@typescript-eslint/no-restricted-imports": ["error", { patterns: [ARIA_PATTERN] }],
    },
  },
  {
    files: ["**/*.model.ts"],
    rules: {
      "@typescript-eslint/no-restricted-imports": [
        "error",
        { patterns: [PURE_PATTERN("model"), ARIA_PATTERN] },
      ],
    },
  },
  // A domain file and a translator hold the same purity as a model: no Angular and no
  // query library, a type-only import included. `web/scripts/boundary-imports-lint-probe.js`
  // proves these blocks and the Aria refusal under each project's config.
  {
    files: ["**/*.domain.ts", "**/*.translate.ts"],
    rules: {
      "@typescript-eslint/no-restricted-imports": [
        "error",
        { patterns: [PURE_PATTERN("domain file or translator"), ARIA_PATTERN] },
      ],
    },
  },
  // A form file builds on Signal Forms and nothing else of Angular's.
  {
    files: ["**/*.form.ts"],
    rules: {
      "@typescript-eslint/no-restricted-imports": [
        "error",
        {
          patterns: [
            {
              regex: "^@angular/(?!forms/signals$)",
              message: "A form file imports only `@angular/forms/signals` from Angular: move the rest to its container or component.",
            },
            {
              group: ["@tanstack/*"],
              message: "A form file is pure of the query library: move the query code to its container.",
            },
            ARIA_PATTERN,
          ],
        },
      ],
    },
  },
  {
    files: ["**/*.html"],
    extends: [
      angular.configs.templateRecommended,
      angular.configs.templateAccessibility,
    ],
    rules: {},
  },
  // Kit owns native control chrome. A distinct native interaction needs a
  // reasoned, single-element template suppression rather than a new CSS name.
  {
    // Each Angular project loads this shared config from its own directory.
    files: ["**/src/**/*.html"],
    ignores: ["**/src/lib/kit/**/*.html", "src/lib/kit/**/*.html"],
    rules: {
      "no-restricted-syntax": [
        "error",
        {
          selector: "Element[name=/^(button|select|input)$/]",
          message: "Use the fleet kit control; explain a genuinely distinct native interaction in an element-level ESLint suppression.",
        },
        {
          selector: "Interpolation > PropertyRead[name=/_at$/]",
          message: "A wire instant renders through <fleet-when [iso]> or a formatter, never as a raw ISO string.",
        },
        {
          selector: "BoundAttribute[name='title'] > ASTWithSource > PropertyRead[name=/_at$/]",
          message: "A wire instant's tooltip comes from <fleet-when> or formatAbsolute, never a raw ISO string.",
        },
      ],
    },
  },
  // An entry names what a consumer outside the declaring unit imports (`bzh:frontend-disjoint-diffs`);
  // a bare `export *` makes that decision unmakeable, since every symbol added under the file it stars
  // becomes public with no diff on the entry. A namespace re-export (`export * as hubApi`) names what it
  // exports and stays legal, and `public-api.ts`, the library aggregate, is not in scope.
  // Each project reads this config from its own directory, so the globs carry no `projects/` prefix.
  // Flat config replaces a rule's options per matching block, so this block restates
  // the clock ban alongside its own selector.
  {
    files: ["**/src/entries/**/*.ts", "src/entries/**/*.ts", "**/src/{shell,runner-shell}-api.ts", "src/{shell,runner-shell}-api.ts"],
    rules: {
      "no-restricted-syntax": [
        "error",
        ...CLOCK_SELECTORS,
        {
          selector: "ExportAllDeclaration:not([exported.name])",
          message: "An entry exports only what a consumer outside the declaring unit imports — name it.",
        },
      ],
    },
  },
  // The workspace's own CommonJS config files (the dev-server proxies, this file).
  // Without this block they are the only source in the repo no linter reads.
  {
    files: ["*.js"],
    extends: [eslint.configs.recommended],
    languageOptions: {
      sourceType: "commonjs",
      globals: { module: "writable", require: "readonly", process: "readonly" },
    },
  },
]);
