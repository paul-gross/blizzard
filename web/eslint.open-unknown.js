// @ts-check
const { builtinRules } = require("eslint/use-at-your-own-risk");

// An unknown vocabulary member is never spelled by hand (`bzh:frontend-domain-boundary`): a type or object literal whose
// two own properties are `kind: 'unknown'` and `raw` is refused, in either order. The selectors walk siblings rather than
// `:has()`, which matches descendants and would flag an object that only contains such a member.
//
// The ban is the built-in `no-restricted-syntax` registered under its own name, as `eslint.fleet-root.js` does, so it
// neither replaces nor is replaced by another block's selectors. Specs are exempt, since their literals pin what
// `openUnknown` returns, and so is the file that declares it. `web/scripts/open-unknown-lint-probe.js` proves it.

const MESSAGE = "An unknown vocabulary member is fleet/core's `Unknown`, built with `openUnknown(raw)`.";

/** Both orders of the two properties under one parent that holds nothing else. */
const pair = (parent, kind, raw) => [`${parent} > ${kind} ~ ${raw}`, `${parent} > ${raw} ~ ${kind}`];

const SELECTORS = [
  ...pair(
    "TSTypeLiteral[members.length=2]",
    "TSPropertySignature[key.name='kind'][typeAnnotation.typeAnnotation.literal.value='unknown']",
    "TSPropertySignature[key.name='raw']",
  ),
  // `kind: 'unknown' as const` holds its literal one level down.
  ...["value.value", "value.expression.value"].flatMap((literal) =>
    pair("ObjectExpression[properties.length=2]", `Property[key.name='kind'][${literal}='unknown']`, "Property[key.name='raw']"),
  ),
];

module.exports = [
  {
    files: ["**/*.ts"],
    ignores: ["**/*.spec.ts", "**/lib/core/open-vocabulary.domain.ts"],
    plugins: { "open-unknown": { rules: { "no-hand-spelled-member": builtinRules.get("no-restricted-syntax") } } },
    rules: {
      "open-unknown/no-hand-spelled-member": ["error", ...SELECTORS.map((selector) => ({ selector, message: MESSAGE }))],
    },
  },
];
