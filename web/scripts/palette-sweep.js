// @ts-check
/*
 * The palette sweep — the tooled half of the board's design-language rule, run inside
 * `web:structural-gate` (`structural-gate.js`'s `main` calls it like any other sweep).
 *
 * A board stylesheet names a role, surface, or overlay token, never a palette hue token and never
 * a colour literal. The sweep reads every `.css` under `projects/` except `fleet/src/lib/core/design/`
 * (the token layer) and `fleet/src/lib/kit/`, and fails a `var(--<hue>)` anywhere in a value, a
 * redefinition of a hue token, and a colour literal in a declaration value. The hue tokens are read
 * from `tokens.css`, so a new shade of a family is refused with no edit here. The kit is swept for
 * gold alone: `--amber-hi`, used or redefined.
 *
 * A stylesheet not yet migrated is named in `PALETTE_EXEMPT_FILES`, which only shrinks: an entry
 * that no longer offends, or whose file is gone, fails as stale. Comments, strings, selectors, and
 * property names never count as literals. Inline `styles:` in `.ts` are not read.
 *
 * Run through `npm run structural-gate`; this module only exports.
 */

const fs = require('node:fs');
const path = require('node:path');
const { PROJECTS_DIR, blankCommentsAndStrings, stylesheets } = require('./deep-selector-sweep');

const TOKENS_FILE = 'fleet/src/lib/core/design/tokens.css';
const DESIGN_DIR = 'fleet/src/lib/core/design/';
const KIT_DIR = 'fleet/src/lib/kit/';
const KIT_HUE = 'amber-hi';

const HUE_FAMILIES = ['snow', 'text', 'label', 'amber', 'orange', 'cyan', 'red', 'green', 'grey'];

const LITERAL_FUNCTIONS = '(?:rgba?|hsla?|oklch|oklab|lab|lch|hwb|color)';
const HEX = '#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})(?![\\w-])';
const LITERAL_SOURCE = `${HEX}|(?<![\\w-])${LITERAL_FUNCTIONS}\\(|(?<![\\w-])(?:black|white)(?![\\w-])`;
const WHOLE_LITERAL = new RegExp(`^(?:${HEX}|${LITERAL_FUNCTIONS}\\([^()]*\\)|black|white)$`);

/**
 * PALETTE_EXEMPT_FILES: stylesheets still naming hue tokens or colour literals, awaiting migration to the role
 * tokens. One path per line under `web/projects/`, sorted, so parallel migration slices remove separate lines.
 * @type {readonly string[]}
 */
const PALETTE_EXEMPT_FILES = [
  'fleet/src/lib/chunk/awaiting-human/chunk-awaiting-human.css',
  'fleet/src/lib/chunk/awaiting-human/chunk-decision-form-view.css',
  'fleet/src/lib/chunk/chunk-card/chunk-blocked.css',
  'fleet/src/lib/chunk/chunk-card/chunk-card.css',
  'fleet/src/lib/chunk/chunk-card/chunk-list-row.css',
  'fleet/src/lib/chunk/chunk-detail/chunk-actions-menu.css',
  'fleet/src/lib/chunk/chunk-detail/chunk-artifact-body.css',
  'fleet/src/lib/chunk/chunk-detail/chunk-artifact-delta.css',
  'fleet/src/lib/chunk/chunk-detail/chunk-artifact-raw-disclosure.css',
  'fleet/src/lib/chunk/chunk-detail/chunk-artifact-survey.css',
  'fleet/src/lib/chunk/chunk-detail/chunk-delivery.css',
  'fleet/src/lib/chunk/chunk-detail/chunk-escalation.css',
  'fleet/src/lib/chunk/chunk-detail/chunk-facts.css',
  'fleet/src/lib/chunk/chunk-detail/chunk-finding-entry.css',
  'fleet/src/lib/chunk/chunk-detail/chunk-timeline.css',
  'fleet/src/lib/chunk/chunk-detail/chunk-urgency.css',
  'fleet/src/lib/chunk/chunk-detail/escalation-takeover.css',
  'fleet/src/lib/chunk/chunk-issue-list/chunk-issue-list.css',
  'fleet/src/lib/chunk/chunk-page/chunk-general-tab.css',
  'fleet/src/lib/chunk/chunk-page/chunk-page-header.css',
  'fleet/src/lib/chunk/chunk-page/chunk-page.css',
  'fleet/src/lib/chunk/work-ref-link/work-ref-link.css',
  'fleet/src/lib/core/viewport/viewport-menu.css',
  'fleet/src/lib/host/gate-badge-group.css',
  'fleet/src/lib/host/subscription-blocks.css',
  'fleet/src/lib/host/subscription-pace-group.css',
  'fleet/src/lib/kit/kit-chip.css',
  'fleet/src/lib/kit/kit-combobox.css',
  'fleet/src/lib/kit/kit-menu-item-radio.css',
  'fleet/src/lib/kit/kit-select.css',
  'fleet/src/lib/kit/kit-tab.css',
  'fleet/src/lib/shell/board-header/board-header.css',
  'fleet/src/lib/shell/mobile-chrome/mobile-appbar.css',
  'fleet/src/lib/shell/mobile-chrome/mobile-titlebar.css',
  'fleet/src/lib/transcripts/chunk-transcripts-tab.css',
  'fleet/src/lib/transcripts/transcript-segment-view.css',
  'fleet/src/lib/transcripts/transcript-viewer.css',
  'hub/src/app/board/activity/activity-view.css',
  'hub/src/app/board/board-list/board-list.css',
  'hub/src/app/board/board-shell/board-column.css',
  'hub/src/app/board/board-shell/board-shell.css',
  'hub/src/app/board/chunk-dock/chunk-artifacts.css',
  'hub/src/app/board/chunk-dock/chunk-detail-panel.css',
  'hub/src/app/board/chunk-dock/chunk-detail.css',
  'hub/src/app/board/chunk/artifact-view.css',
  'hub/src/app/board/fleet-spend/fleet-spend.css',
  'hub/src/app/board/gates/gates-view.css',
  'hub/src/app/board/glance/glance-view.css',
  'hub/src/app/board/node-strip/node-strip.css',
  'hub/src/app/board/questions/questions-view.css',
  'hub/src/app/board/tracks/node-shades.css',
  'hub/src/app/board/tracks/step-drawer-view.css',
  'hub/src/app/board/tracks/tracks-timeline.css',
  'hub/src/app/board/tracks/tracks-view.css',
  'hub/src/app/core/auth/login-buttons.css',
  'hub/src/app/core/auth/no-access.css',
  'hub/src/app/core/auth/tenant-picker.css',
  'hub/src/app/core/chunk-detail-header/chunk-detail-header.css',
  'hub/src/app/core/config-history/config-revisions.css',
  'hub/src/app/core/drawer/drawer-header.css',
  'hub/src/app/core/reorder-grip/reorder-grip.css',
  'hub/src/app/delivery/delivery-chunk.css',
  'hub/src/app/delivery/delivery-drawer-view.css',
  'hub/src/app/delivery/delivery-glance-view.css',
  'hub/src/app/delivery/delivery-history-list.css',
  'hub/src/app/delivery/delivery-list.css',
  'hub/src/app/events/event-detail-view.css',
  'hub/src/app/events/events-view.css',
  'hub/src/app/garden/cadences/cadence-list.css',
  'hub/src/app/garden/cadences/cadence-panel.css',
  'hub/src/app/garden/cadences/chore-form.css',
  'hub/src/app/garden/core/finding-list.css',
  'hub/src/app/garden/findings/finding-fact-timeline.css',
  'hub/src/app/garden/findings/finding-panel.css',
  'hub/src/app/garden/findings/triage/gardening-finding-triage-dialog-view.css',
  'hub/src/app/garden/proposals/proposal-list.css',
  'hub/src/app/garden/proposals/proposal-panel.css',
  'hub/src/app/garden/routines/routine-list.css',
  'hub/src/app/garden/routines/routine-panel.css',
  'hub/src/app/garden/routines/routine-proposal-counts.css',
  'hub/src/app/garden/runs/gardening-run-dialog-view.css',
  'hub/src/app/garden/runs/gardening-run-scope-field.css',
  'hub/src/app/garden/runs/run-delta.css',
  'hub/src/app/garden/runs/run-list.css',
  'hub/src/app/garden/scopes/scope-list.css',
  'hub/src/app/garden/scopes/scope-panel.css',
  'hub/src/app/graphs/graph-detail-header.css',
  'hub/src/app/graphs/graph-detail-lifecycle.css',
  'hub/src/app/graphs/graph-detail.css',
  'hub/src/app/graphs/graph-diagram-detail.css',
  'hub/src/app/graphs/graph-diagram-migration.css',
  'hub/src/app/graphs/graph-diagram-node-shape.css',
  'hub/src/app/graphs/graph-diagram-start.css',
  'hub/src/app/graphs/graph-diagram.css',
  'hub/src/app/graphs/graph-explorer-list.css',
  'hub/src/app/graphs/graph-explorer.css',
  'hub/src/app/graphs/graph-node-table.css',
  'hub/src/app/graphs/graph-session-table.css',
  'hub/src/app/graphs/graphs-page.css',
  'hub/src/app/login/login-page.css',
  'hub/src/app/runners/fleet-detail.css',
  'hub/src/app/runners/fleet-runner-row.css',
  'hub/src/app/runners/fleet-view.css',
  'hub/src/app/runners/host-detail.css',
  'hub/src/app/runners/host-verb-bar.css',
  'hub/src/app/runners/runner-subscription.css',
  'hub/src/app/runners/runner-view.css',
  'hub/src/app/runners/runners-page.css',
  'hub/src/app/runners/served-project-group.css',
  'hub/src/app/runners/status-light.css',
  'hub/src/app/settings/account/account-view.css',
  'hub/src/app/settings/hub-settings/hub-setting-field.css',
  'hub/src/app/settings/hub-settings/hub-setting-switch.css',
  'hub/src/app/settings/hub-settings/hub-settings-view.css',
  'hub/src/app/settings/members/members-list.css',
  'hub/src/app/setup/cards/linked-record-card.css',
  'hub/src/app/setup/cards/record-card-meta.css',
  'hub/src/app/setup/cards/record-card.css',
  'hub/src/app/setup/changes/change-entry-panel.css',
  'hub/src/app/setup/changes/changes-feed-view.css',
  'hub/src/app/setup/config-field-diff.css',
  'hub/src/app/setup/config-field-tree-dialog.css',
  'hub/src/app/setup/config-record-list.css',
  'hub/src/app/setup/config-record-panel.css',
  'hub/src/app/setup/credentials/credential-check-table.css',
  'hub/src/app/setup/projects/project-branch-dialog.css',
  'hub/src/app/setup/projects/project-link-dialog.css',
  'hub/src/app/setup/projects/project-link-panel.css',
  'hub/src/app/setup/projects/project-overview-card.css',
  'hub/src/app/setup/projects/project-record-panel.css',
  'hub/src/app/setup/projects/projects-table.css',
  'hub/src/app/setup/urgencies/urgencies-page.css',
  'hub/src/app/shell/app.css',
  'hub/src/app/shell/lens-picker/lens-picker-view.css',
  'hub/src/app/shell/nav/mobile-titlebar.css',
  'hub/src/app/shell/nav/nav-switcher-panel.css',
  'hub/src/app/shell/nav/nav-switcher.css',
  'hub/src/app/shell/nav/side-nav-brand.css',
  'hub/src/app/shell/nav/side-nav.css',
  'hub/src/app/shell/nav/tenant-menu.css',
  'hub/src/styles.css',
  'runner/src/app/asks/app-asks-view.css',
  'runner/src/app/board/app-panel-layout.css',
  'runner/src/app/board/chunk-dock/chunk-detail-view.css',
  'runner/src/app/board/chunk-dock/machine-detail-header.css',
  'runner/src/app/board/chunk-list/chunk-board.css',
  'runner/src/app/board/rail/board-rail.css',
  'runner/src/app/board/rail/host-panel-view.css',
  'runner/src/app/board/rail/hub-panel-view.css',
  'runner/src/app/core/identity/app-identity.css',
  'runner/src/app/core/identity/session-recovery-view.css',
  'runner/src/app/events/fact-log-view.css',
  'runner/src/app/host/host-environments.css',
  'runner/src/app/host/host-page.css',
  'runner/src/app/host/host-runner-row.css',
  'runner/src/app/host/host-title.css',
  'runner/src/app/runners/heartbeat-freshness.css',
  'runner/src/app/runners/selftest-view.css',
  'runner/src/app/runners/worker-line.css',
  'runner/src/app/settings/host-record-detail-view.css',
  'runner/src/app/settings/host-records-view.css',
  'runner/src/app/settings/settings-history-view.css',
  'runner/src/app/settings/settings-in-force.css',
  'runner/src/app/settings/settings-page.css',
  'runner/src/app/settings/settings-record-view.css',
  'runner/src/app/shell/nav/filter-chips.css',
  'runner/src/styles.css',
];

/** Declarations of `source` — `{ property, value, line }` — outside rule preludes and at-rules.
 * @param {string} source
 */
function declarations(source) {
  const css = blankCommentsAndStrings(source);
  /** @type {{ property: string, value: string, line: number }[]} */
  const out = [];
  let start = 0;
  let depth = 0;
  for (let i = 0; i < css.length; i++) {
    const ch = css[i];
    if (ch === '(' || ch === '[') depth++;
    else if (ch === ')' || ch === ']') depth--;
    else if (depth <= 0 && (ch === ';' || ch === '{' || ch === '}')) {
      if (ch !== '{') {
        const segment = css.slice(start, i);
        const colon = segment.indexOf(':');
        const property = colon < 0 ? '' : segment.slice(0, colon).trim();
        if (/^-{0,2}[A-Za-z_][\w-]*$/.test(property)) {
          const lead = start + (segment.length - segment.trimStart().length);
          out.push({
            property,
            value: segment.slice(colon + 1).trim(),
            line: css.slice(0, lead).split('\n').length,
          });
        }
      }
      start = i + 1;
      depth = 0;
    }
  }
  return out;
}

/** The hue tokens `tokensCss` defines: custom properties whose value is one colour literal and whose name is a
 * family or starts `<family>-`. Names carry no `--`.
 * @param {string} tokensCss
 * @returns {Set<string>}
 */
function hueTokens(tokensCss) {
  /** @type {Set<string>} */
  const hues = new Set();
  for (const { property, value } of declarations(tokensCss)) {
    if (!property.startsWith('--') || !WHOLE_LITERAL.test(value)) continue;
    const name = property.slice(2);
    if (HUE_FAMILIES.some((family) => name === family || name.startsWith(`${family}-`))) hues.add(name);
  }
  return hues;
}

/** The refused tokens and literals of one declaration, in source order.
 * @param {{ property: string, value: string }} declaration
 * @param {ReadonlySet<string>} hues
 */
function refusedIn({ property, value }, hues) {
  /** @type {string[]} */
  const refused = [];
  if (property.startsWith('--') && hues.has(property.slice(2))) refused.push(`${property}:`);
  const plain = value.replace(/url\([^)]*\)/g, 'url()');
  for (const match of plain.matchAll(new RegExp(`var\\(\\s*--([\\w-]+)|${LITERAL_SOURCE}`, 'g'))) {
    if (match[1] === undefined) refused.push(match[0].endsWith('(') ? `${match[0]}…)` : match[0]);
    else if (hues.has(match[1])) refused.push(`var(--${match[1]})`);
  }
  return refused;
}

/** Offences of one stylesheet: `{ line, token }`, kit files judged for gold alone.
 * @param {string} source
 * @param {ReadonlySet<string>} hues
 * @param {boolean} kit
 */
function offences(source, hues, kit) {
  /** @type {{ line: number, token: string }[]} */
  const out = [];
  for (const declaration of declarations(source)) {
    for (const token of refusedIn(declaration, kit ? new Set([KIT_HUE]) : hues)) {
      if (kit && !token.includes(`--${KIT_HUE}`)) continue;
      out.push({ line: declaration.line, token });
    }
  }
  return out;
}

const REMEDY = 'name a role, surface, or overlay token from tokens.css instead';

/**
 * @param {Iterable<readonly [string, string]>} files `[path under projects/, source]` pairs, `/`-separated
 * @param {readonly string[]} exempt
 */
function paletteFindings(files, exempt) {
  const pairs = [...files];
  const tokens = pairs.find(([file]) => file === TOKENS_FILE);
  const hues = tokens ? hueTokens(tokens[1]) : new Set();
  /** @type {string[]} */
  const violations = [];
  /** @type {string[]} */
  const stale = [];
  if (hues.size === 0) {
    violations.push(`  ${TOKENS_FILE}: yields no hue tokens, so the palette sweep would pass anything`);
    return { violations, stale, listed: [] };
  }
  /** @type {Set<string>} */
  const seen = new Set();
  /** @type {Set<string>} */
  const offending = new Set();
  for (const [file, source] of pairs) {
    seen.add(file);
    if (file.startsWith(DESIGN_DIR)) continue;
    const found = offences(source, hues, file.startsWith(KIT_DIR));
    if (found.length === 0) continue;
    offending.add(file);
    if (exempt.includes(file)) continue;
    for (const { line, token } of found) violations.push(`  ${file}:${line}: ${token} — ${REMEDY}`);
  }
  for (const file of exempt) {
    if (!seen.has(file)) stale.push(`  ${file}: the file is gone`);
    else if (!offending.has(file)) stale.push(`  ${file}: no longer offends`);
  }
  return { violations, stale, listed: [...offending].sort() };
}

/** @returns {[string, string][]} */
function projectFiles() {
  return stylesheets(PROJECTS_DIR).map(
    (file) =>
      /** @type {[string, string]} */ ([
        path.relative(PROJECTS_DIR, file).split(path.sep).join('/'),
        fs.readFileSync(file, 'utf8'),
      ]),
  );
}

function sweepPalette() {
  const { violations, stale } = paletteFindings(projectFiles(), PALETTE_EXEMPT_FILES);
  return { violations, stale };
}

/** Prove the detector can still fail before trusting it over a tree that holds no violation. */
function assertPaletteDetectorWorks() {
  const app = 'hub/src/app/probe.css';
  const kit = `${KIT_DIR}probe.css`;
  const tokens = `:root { --amber-hi: #ffcf8a; --cyan: #5cd1e5; --red: #f05c6c; --text: #b8c6d8; --line: #131d30;
    --project-teal: #1abc9c; --overlay-25: rgb(0 0 0 / 25%); --black: #000; --c-ref: var(--amber-hi); }`;
  const withTokens = (/** @type {[string, string][]} */ ...files) =>
    /** @type {[string, string][]} */ ([[TOKENS_FILE, tokens], ...files]);
  const rule = (/** @type {string} */ body) => `.a {\n  ${body}\n}`;
  /** @type {{ name: string, files: [string, string][], exempt?: readonly string[], tokens?: string[], stale?: number,
   *   violations?: number }[]} */
  const cases = [
    {
      name: 'var(--amber-hi)',
      files: withTokens([app, rule('color: var(--amber-hi);')]),
      tokens: ['var(--amber-hi)'],
    },
    {
      name: 'a hue token with a literal fallback',
      files: withTokens([app, rule('color: var(--red, #c33);')]),
      tokens: ['var(--red)', '#c33'],
    },
    {
      name: 'a hex literal',
      files: withTokens([app, rule('color: #f2b25c;')]),
      tokens: ['#f2b25c'],
    },
    {
      name: 'an rgba literal',
      files: withTokens([app, rule('background: rgba(0, 0, 0, 0.4);')]),
      tokens: ['rgba(…)'],
    },
    {
      name: 'an oklch literal',
      files: withTokens([app, rule('color: oklch(70% 0.1 200);')]),
      tokens: ['oklch(…)'],
    },
    {
      name: 'a shade planted in tokens.css',
      files: [
        [TOKENS_FILE, `${tokens}\n:root { --amber-glow: #ffe0a0; }`],
        [app, rule('color: var(--amber-glow);')],
      ],
      tokens: ['var(--amber-glow)'],
    },
    {
      name: 'an hsl literal',
      files: withTokens([app, rule('color: hsl(200 50% 50%);')]),
      tokens: ['hsl(…)'],
    },
    {
      name: 'an hwb literal',
      files: withTokens([app, rule('color: hwb(200 10% 10%);')]),
      tokens: ['hwb(…)'],
    },
    {
      name: 'a lab literal',
      files: withTokens([app, rule('color: lab(50% 40 59);')]),
      tokens: ['lab(…)'],
    },
    {
      name: 'an lch literal',
      files: withTokens([app, rule('color: lch(50% 40 59);')]),
      tokens: ['lch(…)'],
    },
    {
      name: 'an oklab literal',
      files: withTokens([app, rule('color: oklab(50% 0.1 0.1);')]),
      tokens: ['oklab(…)'],
    },
    {
      name: 'a color() literal',
      files: withTokens([app, rule('color: color(display-p3 1 0 0);')]),
      tokens: ['color(…)'],
    },
    {
      name: 'white as a whole value',
      files: withTokens([app, rule('color: white;')]),
      tokens: ['white'],
    },
    {
      name: 'a hue mixed with black',
      files: withTokens([app, rule('background: color-mix(in srgb, var(--cyan) 5%, black);')]),
      tokens: ['var(--cyan)', 'black'],
    },
    {
      name: 'a hue token redefined',
      files: withTokens([app, rule('--text: var(--cyan);')]),
      tokens: ['--text:', 'var(--cyan)'],
    },
    {
      name: 'a hue in a multi-declaration line',
      files: withTokens([app, rule('margin: 0; color: var(--red); padding: 0;')]),
      tokens: ['var(--red)'],
    },
    {
      name: 'gold in the kit',
      files: withTokens([kit, rule('color: var(--amber-hi);')]),
      tokens: ['var(--amber-hi)'],
    },
    {
      name: 'gold redefined in the kit',
      files: withTokens([kit, rule('--amber-hi: red;')]),
      tokens: ['--amber-hi:'],
    },
    {
      name: 'another hue in the kit',
      files: withTokens([kit, rule('color: var(--cyan); background: #000;')]),
      tokens: [],
    },
    {
      name: 'a role, surface, and overlay token',
      files: withTokens([
        app,
        rule('color: var(--c-ref); border: 1px solid var(--line); background: var(--overlay-25);'),
      ]),
      tokens: [],
    },
    {
      name: 'chrome, project, viz, and black-named tokens',
      files: withTokens([
        app,
        rule(
          'color: var(--chrome-line); background: var(--project-teal); border-color: var(--viz-track-hue-0); fill: var(--black);',
        ),
      ]),
      tokens: [],
    },
    {
      name: 'white-space and a #panel-id selector',
      files: withTokens([app, '#panel-id {\n  white-space: nowrap;\n}']),
      tokens: [],
    },
    {
      name: 'a comment and a string',
      files: withTokens([app, `/* var(--red) #fff */\n.a::after {\n  content: "#fff var(--red)";\n}`]),
      tokens: [],
    },
    {
      name: 'a url fragment',
      files: withTokens([app, rule('background: url(#fade);')]),
      tokens: [],
    },
    {
      name: 'a listed offender',
      files: withTokens([app, rule('color: #fff;')]),
      exempt: [app],
      tokens: [],
      violations: 0,
    },
    {
      name: 'a listed clean file',
      files: withTokens([app, rule('color: var(--c-ref);')]),
      exempt: [app],
      tokens: [],
      stale: 1,
    },
    {
      name: 'a listed missing file',
      files: withTokens([app, rule('color: var(--c-ref);')]),
      exempt: ['hub/src/app/gone.css'],
      tokens: [],
      stale: 1,
    },
    {
      name: 'the token layer itself',
      files: withTokens([`${DESIGN_DIR}other.css`, rule('color: #fff;')]),
      tokens: [],
    },
    {
      name: 'a tokens.css with no hue',
      files: [
        [TOKENS_FILE, ':root { --line: #131d30; }'],
        [app, rule('color: #fff;')],
      ],
      violations: 1,
    },
  ];
  for (const { name, files, exempt = [], tokens: expected, stale = 0, violations } of cases) {
    const found = paletteFindings(files, exempt);
    const count = expected ? expected.length : (violations ?? 0);
    const refused = found.violations.map((line) => line.split(' — ')[0].replace(/^ {2}[^:]+:\d+: /, ''));
    const ok = expected ? JSON.stringify(refused) === JSON.stringify(expected) : found.violations.length === count;
    if (!ok || found.stale.length !== stale) {
      throw new Error(
        `structural-gate: the palette detector misread ${name}: refused ${JSON.stringify(refused)} with ` +
          `${found.stale.length} stale, expected ${JSON.stringify(expected ?? count)} and ${stale}`,
      );
    }
  }
  const lined = paletteFindings(withTokens([app, '/* a\n   b */\n.a {\n  margin: 0;\n  color: #fff;\n}']), []);
  if (lined.violations[0]?.split(' — ')[0] !== `  ${app}:5: #fff`) {
    throw new Error(`structural-gate: the palette detector misreported a line: ${lined.violations[0]}`);
  }
}

module.exports = { assertPaletteDetectorWorks, sweepPalette };
