// @ts-check
/*
 * The deep-selector sweep — the tooled half of `bzh:frontend-own-styles`, run inside
 * `web:structural-gate` (`structural-gate.js`'s `main` calls it like any other sweep).
 *
 * `::ng-deep`, and the `>>>` and `/deep/` spellings Angular's compiler treats as the same selector,
 * reach through emulated encapsulation into markup a stylesheet does not own. The sweep reads every
 * `.css` under `projects/` and fails each selector that holds one, the kit's own stylesheets
 * included. Only a selector listed in `DEEP_SELECTOR_EXEMPT` passes, and an entry that matches
 * nothing fails as stale. CSS comments and quoted strings are ignored. Inline `styles:` in `.ts` are
 * not read.
 *
 * Run through `npm run structural-gate`; this module only exports.
 */

const fs = require('node:fs');
const path = require('node:path');

const PROJECTS_DIR = path.resolve(__dirname, '..', 'projects');

const DEEP_COMBINATOR = /::ng-deep|>>>|\/deep\//;

const KIT_DIALOG = 'fleet/src/lib/kit/kit-dialog.css';
const KIT_DIALOG_REASON =
  "KitDialog's header slot: the projected heading takes the dialog title's look, and it is the caller's element.";

/** @typedef {{ file: string, selector: string, reason: string }} Exemption */

/** @type {readonly Exemption[]} */
const DEEP_SELECTOR_EXEMPT = [
  { file: KIT_DIALOG, selector: ':host ::ng-deep [fleetKitDialogHeader] :is(h2, h3)', reason: KIT_DIALOG_REASON },
  { file: KIT_DIALOG, selector: ':host ::ng-deep :is(h2, h3)[fleetKitDialogHeader]', reason: KIT_DIALOG_REASON },
];

/** `source` with comments blanked to spaces and string contents emptied, newlines kept so line numbers hold.
 * @param {string} source
 */
function blankCommentsAndStrings(source) {
  return source.replace(/\/\*[\s\S]*?\*\/|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'/g, (match) =>
    match.startsWith('/*') ? match.replace(/[^\n]/g, ' ') : '""',
  );
}

/** Every selector in `source` — each comma-separated part of each rule's prelude — with its first line.
 * @param {string} source
 */
function selectors(source) {
  const css = blankCommentsAndStrings(source);
  /** @type {{ selector: string, line: number }[]} */
  const out = [];
  let start = 0;
  let depth = 0;
  /** @type {number[]} */
  let commas = [];
  for (let i = 0; i < css.length; i++) {
    const ch = css[i];
    if (ch === '(' || ch === '[') depth++;
    else if (ch === ')' || ch === ']') depth--;
    else if (ch === ',' && depth === 0) commas.push(i);
    else if (ch === '{' || ch === '}' || ch === ';') {
      if (ch === '{') {
        let from = start;
        for (const to of [...commas, i]) {
          const part = css.slice(from, to);
          const lead = from + (part.length - part.trimStart().length);
          out.push({ selector: part.trim().replace(/\s+/g, ' '), line: css.slice(0, lead).split('\n').length });
          from = to + 1;
        }
      }
      start = i + 1;
      depth = 0;
      commas = [];
    }
  }
  return out;
}

/**
 * @param {Iterable<readonly [string, string]>} files `[path under projects/, source]` pairs, `/`-separated
 * @param {readonly Exemption[]} exempt
 */
function deepSelectorFindings(files, exempt) {
  /** @type {string[]} */
  const violations = [];
  /** @type {Set<Exemption>} */
  const used = new Set();
  for (const [file, source] of files) {
    for (const { selector, line } of selectors(source)) {
      if (!DEEP_COMBINATOR.test(selector)) continue;
      const entry = exempt.find((e) => e.file === file && e.selector === selector);
      if (entry) used.add(entry);
      else violations.push(`  ${file}:${line}: ${selector}`);
    }
  }
  const stale = exempt.filter((e) => !used.has(e)).map((e) => `  ${e.file}: ${e.selector}`);
  return { violations, stale };
}

/** @param {string} dir @returns {string[]} */
function stylesheets(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    if (entry.name === 'node_modules' || entry.name.startsWith('.')) return [];
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return stylesheets(full);
    return entry.name.endsWith('.css') ? [full] : [];
  });
}

function sweepDeepSelectors() {
  return deepSelectorFindings(
    stylesheets(PROJECTS_DIR).map((file) =>
      /** @type {const} */ ([path.relative(PROJECTS_DIR, file).split(path.sep).join('/'), fs.readFileSync(file, 'utf8')]),
    ),
    DEEP_SELECTOR_EXEMPT,
  );
}

/** Prove the detector can still fail before trusting it over a tree that holds no violation. */
function assertDeepSelectorDetectorWorks() {
  const app = 'hub/src/app/probe.css';
  const kit = 'fleet/src/lib/kit/probe.css';
  /** @type {readonly Exemption[]} */
  const slot = [DEEP_SELECTOR_EXEMPT[0]];
  const slotRule = `${slot[0].selector} {\n  margin: 0;\n}\n`;
  /** @type {{ name: string, files: [string, string][], exempt?: readonly Exemption[], violations: number, stale: number,
   *   first?: string }[]} */
  const cases = [
    { name: 'a deep rule in an app file', files: [[app, '.a ::ng-deep .b { color: red; }']], violations: 1, stale: 0 },
    { name: 'the exempt selector in another kit file', files: [[kit, slotRule]], exempt: slot, violations: 1, stale: 1 },
    { name: 'the >>> alias', files: [[app, '.a >>> .b {}']], violations: 1, stale: 0 },
    { name: 'the /deep/ alias', files: [[app, '.a /deep/ .b {}']], violations: 1, stale: 0 },
    { name: 'a deep rule nested in @media', files: [[app, '@media (x) {\n  .a ::ng-deep .b {}\n}']], violations: 1, stale: 0 },
    {
      name: 'the line of a deep selector below a comment and a plain selector',
      files: [[app, '/* one\n   two */\n.a,\n.b ::ng-deep .c {}']],
      violations: 1,
      stale: 0,
      first: `  ${app}:4: .b ::ng-deep .c`,
    },
    {
      name: 'another selector in the exempt file',
      files: [[KIT_DIALOG, `${slotRule}:host ::ng-deep .b {}`]],
      exempt: slot,
      violations: 1,
      stale: 0,
    },
    { name: 'a stale exemption', files: [[KIT_DIALOG, '.panel {}']], exempt: slot, violations: 0, stale: 1 },
    { name: 'the dialog slot', files: [[KIT_DIALOG, slotRule]], exempt: slot, violations: 0, stale: 0 },
    { name: 'a comment mention', files: [[app, '/* no ::ng-deep, >>> or /deep/ */\n.a {}']], violations: 0, stale: 0 },
    { name: 'a quoted mention', files: [[app, '.a::after { content: ">>> {"; }']], violations: 0, stale: 0 },
  ];
  for (const { name, files, exempt = [], violations, stale, first } of cases) {
    const found = deepSelectorFindings(files, exempt);
    if (found.violations.length !== violations || found.stale.length !== stale) {
      throw new Error(
        `structural-gate: the deep-selector detector misread ${name}: ` +
          `${found.violations.length} violation(s) and ${found.stale.length} stale, expected ${violations} and ${stale}`,
      );
    }
    if (first !== undefined && found.violations[0] !== first) {
      throw new Error(`structural-gate: the deep-selector detector misreported ${name}: ${found.violations[0]}`);
    }
  }
}

module.exports = {
  PROJECTS_DIR,
  assertDeepSelectorDetectorWorks,
  blankCommentsAndStrings,
  stylesheets,
  sweepDeepSelectors,
};
