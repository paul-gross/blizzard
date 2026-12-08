// @ts-check
// Proves `web:lint`'s hand-spelled unknown member ban (`bzh:frontend-domain-boundary`): the two-property type and object
// literal are refused in either order, `as const` included, in a source file and a story alike; a three-property frame,
// a `rawKind` arm, another discriminant key or word, a spec, and `open-vocabulary.domain.ts` pass, and that file keeps the clock ban — under each project's
// config as `ng lint` reads it, and the exemplars' as `exemplar-check` does.
const assert = require('node:assert/strict');
const path = require('node:path');
const { ESLint } = require('eslint');

const RULE = 'open-unknown/no-hand-spelled-member';
const REFUSED = [
  "export type Word = 'a' | { readonly kind: 'unknown'; readonly raw: string };\n",
  "export type Word = 'a' | { readonly raw: string; readonly kind: 'unknown' };\n",
  "export const word = (raw: string) => ({ kind: 'unknown', raw });\n",
  "export const word = (value: string) => ({ raw: value, kind: 'unknown' });\n",
  "export const word = (raw: string) => ({ kind: 'unknown' as const, raw });\n",
  "export const word = (raw: string) => ({ raw, kind: 'unknown' as const });\n",
];
const PASSES = [
  "export type Frame = { readonly kind: 'unknown'; readonly type: string; readonly raw: unknown };\n",
  "export const frame = (type: string, raw: unknown) => ({ kind: 'unknown', type, raw });\n",
  "export type Box = { readonly kind: 'box'; readonly frame: { kind: 'unknown'; type: string; raw: unknown } };\n",
  "export const box = (type: string) => ({ kind: 'box', frame: { kind: 'unknown', type, raw: null } });\n",
  "export type Turn = { readonly kind: 'unknown'; readonly rawKind: string };\n",
  "export const turn = (rawKind: string) => ({ kind: 'unknown', rawKind });\n",
  "export type Other = { readonly kind: 'unlisted'; readonly raw: string };\n",
  "export type Other = { readonly status: 'unknown'; readonly raw: string };\n",
  "export const other = (raw: string) => ({ kind: 'unlisted', raw });\n",
  "export const other = (raw: string) => ({ status: 'unknown', raw });\n",
  "export const other = (raw: string) => ({ kind: 'unlisted' as const, raw });\n",
  "export const other = (raw: string) => ({ status: 'unknown' as const, raw });\n",
];
const PROJECTS = [
  { config: 'projects/hub/eslint.config.js', file: 'projects/hub/src/app/board/board-page.ts' },
  { config: 'projects/hub/eslint.config.js', file: 'projects/hub/src/app/garden/cadences/cadence-list.stories.ts' },
  { config: 'projects/runner/eslint.config.js', file: 'projects/runner/src/app/core/lease.translate.ts' },
  { config: 'projects/fleet/eslint.config.js', file: 'projects/fleet/src/lib/sse/hub-events.domain.ts' },
  { config: 'eslint.exemplars.config.js', file: 'hub/src/app/exemplar.ts', cwd: '../exemplars/web' },
];
const EXEMPT = [
  { config: 'projects/hub/eslint.config.js', file: 'projects/hub/src/app/board/board-page.spec.ts' },
  { config: 'projects/fleet/eslint.config.js', file: 'projects/fleet/src/lib/core/open-vocabulary.domain.ts' },
];
const CLOCK = 'export const now = () => Date.now();\n';

async function main() {
  // Each config read from the directory its gate runs in (`web/` for `ng lint`, the exemplar tree for
  // `exemplar-check`), whatever the working directory here.
  const web = path.resolve(__dirname, '..');
  const ruleIds = async (project, code) => {
    const cwd = path.resolve(web, project.cwd ?? '.');
    const eslint = new ESLint({ cwd, overrideConfigFile: path.join(web, project.config) });
    const [result] = await eslint.lintText(code, { filePath: project.file });
    return result.messages.map((message) => message.ruleId);
  };
  for (const project of PROJECTS) {
    for (const code of REFUSED) {
      assert((await ruleIds(project, code)).includes(RULE), `${project.file} under ${project.config} must refuse:\n${code}`);
    }
    for (const code of PASSES) {
      assert(!(await ruleIds(project, code)).includes(RULE), `${project.file} under ${project.config} must accept:\n${code}`);
    }
  }
  for (const project of EXEMPT) {
    for (const code of REFUSED) {
      assert(!(await ruleIds(project, code)).includes(RULE), `${project.file} is exempt and must accept:\n${code}`);
    }
  }
  const [, declaring] = EXEMPT;
  assert((await ruleIds(declaring, CLOCK)).includes('no-restricted-syntax'), `${declaring.file} must keep the clock ban`);
  console.log('open-unknown-lint-probe: a hand-spelled unknown member is refused, and the exempt files and frames pass');
}

main().catch((error) => { console.error(error); process.exitCode = 1; });
