// @ts-check
// Standalone proof for the form-adoption census; not yet wired into structural-gate.
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const assert = require('node:assert/strict');
const ts = require('typescript');
const { BindingType, Interpolation, parseTemplate, TmplAstElement } = require('@angular/compiler');

const PROJECTS = path.resolve(__dirname, '../projects');
const CONTROLS = new Set([
  'fleet-kit-text-input', 'fleet-kit-select', 'fleet-kit-checkbox', 'fleet-kit-option-group',
  'fleet-kit-number-input', 'fleet-kit-color-input', 'fleet-kit-combobox', 'fleet-kit-or-default',
]);

// A path, control, and distinguishing literal attribute identify each approved site, not a whole file.
const EXEMPTIONS = [
  ...['severity', 'runner', 'chunk'].map((x) => ({
    path: 'hub/src/app/events/events-view.html', control: 'fleet-kit-select',
    needle: `testid="events-${x}-filter"`, reason: 'filter: narrows events without saving',
  })),
  ...['routine', 'scope', 'class', 'state'].map((x) => ({
    path: 'hub/src/app/garden/findings/gardening-findings-page.html', control: 'fleet-kit-select',
    needle: `testid="gardening-findings-${x}-filter"`, reason: 'filter: narrows findings without saving',
  })),
  ...['class', 'routine'].map((x) => ({
    path: 'hub/src/app/garden/proposals/gardening-proposals-page.html', control: 'fleet-kit-select',
    needle: `testid="gardening-proposal-${x}-filter"`, reason: 'filter: narrows proposals without saving',
  })),
  { path: 'hub/src/app/settings/members/members-list.html', control: 'fleet-kit-select',
    needle: 'testid="members-list-role-select"', reason: 'acts on pick: changes the member role' },
  { path: 'hub/src/app/setup/config-mark-input.html', control: 'fleet-kit-text-input',
    needle: "[ariaLabel]=\"ariaLabel() + ' emoji'\"", reason: 'composite internals: mark input implements FormValueControl' },
  { path: 'hub/src/app/setup/projects/project-color-picker.html', control: 'fleet-kit-color-input',
    needle: 'testid="project-color-custom-input"', reason: 'composite internals: project color picker' },
  { path: 'hub/src/app/setup/urgencies/urgency-detail-view.html', control: 'fleet-kit-select',
    needle: 'ariaLabel="Destination urgency"', reason: 'lifecycle argument: destination for retire' },
];

/** @param {string} rel */
function inScope(rel) {
  return /^(hub|runner|fleet)\/src\//.test(rel) && !rel.startsWith('fleet/src/lib/kit/') &&
    !/\.(spec|stories)\.ts$|\.form-story\.html$|\.d\.ts$/.test(rel);
}

/** @param {string} dir */
function readSources(dir) {
  const sources = new Map();
  /** @param {string} current */
  function visit(current) {
    for (const ent of fs.readdirSync(current, { withFileTypes: true })) {
      if (ent.name.startsWith('.') || ent.name === 'node_modules') continue;
      const file = path.join(current, ent.name);
      if (ent.isDirectory()) visit(file);
      else {
        const rel = path.relative(dir, file).split(path.sep).join('/');
        if (inScope(rel) && /\.(html|ts)$/.test(rel)) sources.set(rel, fs.readFileSync(file, 'utf8'));
      }
    }
  }
  visit(dir);
  return sources;
}

/** @param {Map<string, string>} sources */
function templates(sources) {
  const result = [];
  for (const [rel, text] of sources) {
    if (!inScope(rel)) continue;
    if (rel.endsWith('.html')) {
      result.push({ path: rel, text, line: 1 });
    } else if (rel.endsWith('.ts')) {
      const sf = ts.createSourceFile(rel, text, ts.ScriptTarget.Latest, true);
      const componentNames = new Set(['Component']);
      const angularNamespaces = new Set();
      for (const statement of sf.statements) {
        if (!ts.isImportDeclaration(statement) || !ts.isStringLiteral(statement.moduleSpecifier) ||
            statement.moduleSpecifier.text !== '@angular/core') continue;
        const bindings = statement.importClause?.namedBindings;
        if (bindings && ts.isNamespaceImport(bindings)) angularNamespaces.add(bindings.name.text);
        if (bindings && ts.isNamedImports(bindings)) {
          for (const element of bindings.elements) {
            if ((element.propertyName ?? element.name).text === 'Component') componentNames.add(element.name.text);
          }
        }
      }
      /** @param {ts.Node} n */
      const visit = (n) => {
        if (ts.isClassDeclaration(n)) {
          for (const decorator of ts.getDecorators(n) ?? []) {
            const expr = decorator.expression;
            if (!ts.isCallExpression(expr)) continue;
            const callee = expr.expression;
            if (!(ts.isIdentifier(callee) && componentNames.has(callee.text)) &&
                !(ts.isPropertyAccessExpression(callee) && ts.isIdentifier(callee.expression) &&
                  angularNamespaces.has(callee.expression.text) && callee.name.text === 'Component')) continue;
            const meta = expr.arguments[0];
            if (!meta || !ts.isObjectLiteralExpression(meta)) continue;
            for (const prop of meta.properties) {
              if (ts.isPropertyAssignment(prop) &&
                  (ts.isIdentifier(prop.name) || ts.isStringLiteral(prop.name)) && prop.name.text === 'template' &&
                  ts.isStringLiteralLike(prop.initializer)) {
                result.push({ path: rel, text: prop.initializer.text, line: sf.getLineAndCharacterOfPosition(prop.initializer.getStart(sf) + 1).line + 1 });
              }
            }
          }
        }
        n.forEachChild(visit);
      };
      visit(sf);
    }
  }
  return result;
}

/** @param {Map<string, string>} sources @param {typeof EXEMPTIONS} [exemptions] */
function census(sources, exemptions = EXEMPTIONS) {
  const hits = [];
  for (const template of templates(sources)) {
    const parsed = parseTemplate(template.text, template.path);
    if (parsed.errors?.length) throw new Error(`Cannot parse ${template.path}: ${parsed.errors[0].msg}`);
    /** @param {unknown} node @param {boolean} boundGroup */
    function visit(node, boundGroup) {
      if (!node || typeof node !== 'object') return;
      if (Array.isArray(node)) { for (const child of node) visit(child, boundGroup); return; }
      if (node instanceof TmplAstElement) {
        const bound = node.inputs.some((input) =>
          input.name === 'formField' && input.type === BindingType.Property && !(input.value.ast instanceof Interpolation));
        const isGroup = node.name === 'fleet-kit-option-group';
        if ((CONTROLS.has(node.name) && !bound) || (node.name === 'fleet-kit-option' && !boundGroup)) {
          const start = node.startSourceSpan.start.offset;
          const tag = template.text.slice(start, node.startSourceSpan.end.offset);
          hits.push({ path: template.path, line: template.line + node.startSourceSpan.start.line,
            control: node.name, tag, attributes: [...node.attributes, ...node.inputs].map((attr) => attr.sourceSpan.toString()) });
        }
        boundGroup = isGroup ? bound : boundGroup;
      }
      for (const [key, value] of Object.entries(node)) {
        if (['children', 'branches', 'cases', 'groups', 'unknownBlocks', 'empty', 'mainBlock',
          'placeholder', 'loading', 'error'].includes(key)) visit(value, boundGroup);
      }
    }
    visit(parsed.nodes, false);
  }
  const matches = exemptions.map((exemption) => hits.filter((hit) =>
    hit.path === exemption.path && hit.control === exemption.control && hit.attributes.includes(exemption.needle)));
  const errors = [];
  matches.forEach((sites, i) => {
    if (sites.length !== 1) errors.push(`exemption ${exemptions[i].path} ${exemptions[i].needle}: ${sites.length} matches`);
  });
  const classified = hits.map((hit) => {
    const indexes = matches.flatMap((sites, i) => sites.includes(hit) ? [i] : []);
    if (indexes.length > 1) errors.push(`ambiguous exemptions: ${hit.path}:${hit.line} ${hit.control}`);
    return { ...hit, reason: indexes.length === 1 && matches[indexes[0]].length === 1
      ? exemptions[indexes[0]].reason : 'violation' };
  });
  return { hits: classified.sort((a, b) => a.path.localeCompare(b.path) || a.line - b.line), errors };
}

function assertDetectorWorks() {
  const sources = new Map([
    ['hub/src/example.html', `<fleet-kit-select testid="approved" />
<fleet-kit-select [formField]="f.value" />
<fleet-kit-checkbox />
<fleet-kit-or-default />
<fleet-kit-option-group [formField]="f.group">@if (ok) { <fleet-kit-option /> }</fleet-kit-option-group>
<fleet-kit-option-group><fleet-kit-option /></fleet-kit-option-group>
<fleet-kit-option />`],
    ['runner/src/inline.ts', "@Component({template: `<fleet-kit-text-input />`}) class Example {}"],
    ['fleet/src/lib/example.html', "@switch (kind) { @case ('a') { <fleet-kit-combobox /> } }"],
    ['fleet/src/lib/kit/internal.html', '<fleet-kit-select />'],
    ['hub/src/example.stories.ts', '@Component({template: `<fleet-kit-select />`}) class Story {}'],
    ['hub/src/example.spec.ts', '@Component({template: `<fleet-kit-select />`}) class Spec {}'],
  ]);
  const exemptions = [{ path: 'hub/src/example.html', control: 'fleet-kit-select', needle: 'testid="approved"', reason: 'filter' }];
  const result = census(sources, exemptions);
  assert.deepEqual(result.errors, []);
  assert.deepEqual(result.hits.map((x) => [x.path, x.line, x.control, x.reason]), [
    ['fleet/src/lib/example.html', 1, 'fleet-kit-combobox', 'violation'],
    ['hub/src/example.html', 1, 'fleet-kit-select', 'filter'],
    ['hub/src/example.html', 3, 'fleet-kit-checkbox', 'violation'],
    ['hub/src/example.html', 4, 'fleet-kit-or-default', 'violation'],
    ['hub/src/example.html', 6, 'fleet-kit-option-group', 'violation'],
    ['hub/src/example.html', 6, 'fleet-kit-option', 'violation'],
    ['hub/src/example.html', 7, 'fleet-kit-option', 'violation'],
    ['runner/src/inline.ts', 1, 'fleet-kit-text-input', 'violation'],
  ]);
  assert.equal(census(sources, [...exemptions, { ...exemptions[0] }]).errors.length, 1);
  assert.equal(census(sources, [{ ...exemptions[0], needle: 'missing' }]).errors.length, 1);
  const duplicate = new Map(sources);
  duplicate.set('hub/src/example.html', sources.get('hub/src/example.html') + '<fleet-kit-select testid="approved" />');
  assert.equal(census(duplicate, exemptions).errors.length, 1);
  const lookalikes = census(new Map([['hub/src/example.html', `<fleet-kit-select data-testid="approved" [attr.formField]="f" />
<fleet-kit-option-group [attr.formField]="f"><fleet-kit-option /></fleet-kit-option-group>`]]), exemptions);
  assert.equal(lookalikes.errors.length, 1);
  assert.deepEqual(lookalikes.hits.map((hit) => [hit.control, hit.reason]), [
    ['fleet-kit-select', 'violation'], ['fleet-kit-option-group', 'violation'], ['fleet-kit-option', 'violation'],
  ]);
  const interpolation = census(new Map([['hub/src/interpolation.html', `<fleet-kit-select formField="{{ f }}" />
<fleet-kit-option-group formField="{{ f }}"><fleet-kit-option /></fleet-kit-option-group>
<fleet-kit-select [formField]="f" />
<fleet-kit-option-group [formField]="f"><fleet-kit-option /></fleet-kit-option-group>`]]), []);
  assert.deepEqual(interpolation.hits.map((hit) => [hit.line, hit.control]), [
    [1, 'fleet-kit-select'], [2, 'fleet-kit-option-group'], [2, 'fleet-kit-option'],
  ]);
  const inline = census(new Map([['runner/src/aliases.ts', `import { Component as C } from '@angular/core';
import * as ng from '@angular/core';
@C({ "template": '<fleet-kit-select />' }) class A {}
@ng.Component({ 'template': '<fleet-kit-checkbox />' }) class B {}`]]), []);
  assert.deepEqual(inline.hits.map((hit) => [hit.line, hit.control]), [
    [3, 'fleet-kit-select'], [4, 'fleet-kit-checkbox'],
  ]);
}

/** Exercise the real exemption roster and filesystem discovery together. */
function assertRosterAndDiscoveryWork() {
  const base = process.env.BLIZZARD_TMPDIR || os.tmpdir();
  fs.mkdirSync(base, { recursive: true });
  const dir = fs.mkdtempSync(path.join(base, 'form-census-'));
  /** @param {string} rel @param {string} text */
  const write = (rel, text) => {
    const target = path.join(dir, rel);
    fs.mkdirSync(path.dirname(target), { recursive: true });
    fs.writeFileSync(target, text);
  };
  try {
    const byPath = new Map();
    for (const exemption of EXEMPTIONS) {
      const tags = byPath.get(exemption.path) ?? [];
      tags.push(`<${exemption.control} ${exemption.needle} />`, `<${exemption.control} />`);
      byPath.set(exemption.path, tags);
    }
    for (const [rel, tags] of byPath) write(rel, tags.join('\n'));
    for (const project of ['hub', 'runner', 'fleet']) {
      write(`${project}/src/discovery/external.html`, '<fleet-kit-number-input />');
      write(`${project}/src/discovery/inline.ts`, '@Component({template: `<fleet-kit-combobox />`}) class Inline {}');
      write(`${project}/src/discovery/ignored.spec.ts`, '@Component({template: `<fleet-kit-select />`}) class Spec {}');
      write(`${project}/src/discovery/ignored.stories.ts`, '@Component({template: `<fleet-kit-select />`}) class Story {}');
      write(`${project}/src/discovery/ignored.form-story.html`, '<fleet-kit-select />');
    }
    write('fleet/src/lib/kit/ignored.html', '<fleet-kit-select />');
    const sources = readSources(dir);
    const result = census(sources);
    assert.deepEqual(result.errors, []);
    assert.equal(result.hits.length, EXEMPTIONS.length * 2 + 6);
    for (const exemption of EXEMPTIONS) {
      const found = result.hits.filter((hit) =>
        hit.path === exemption.path && hit.control === exemption.control && hit.tag.includes(exemption.needle));
      assert.equal(found.length, 1, `missing roster site ${exemption.path} ${exemption.needle}`);
      assert.equal(found[0].reason, exemption.reason);
      const next = result.hits.find((hit) =>
        hit.path === found[0].path && hit.line === found[0].line + 1 && hit.control === found[0].control);
      assert.equal(next?.reason, 'violation', `adjacent control exempted at ${exemption.path}:${found[0].line + 1}`);
    }
    for (const project of ['hub', 'runner', 'fleet']) {
      for (const [file, control] of [['external.html', 'fleet-kit-number-input'], ['inline.ts', 'fleet-kit-combobox']]) {
        assert.ok(result.hits.some((hit) =>
          hit.path === `${project}/src/discovery/${file}` && hit.control === control && hit.reason === 'violation'));
      }
    }
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

if (require.main === module) {
  assertDetectorWorks();
  assertRosterAndDiscoveryWork();
  const result = census(readSources(PROJECTS));
  console.log('form-adoption detector fixtures passed');
  for (const hit of result.hits) console.log(`projects/${hit.path}:${hit.line} ${hit.control}: ${hit.reason}`);
  for (const error of result.errors) console.error(error);
  if (result.errors.length) process.exitCode = 1;
}

module.exports = { assertDetectorWorks, assertRosterAndDiscoveryWork, census, readSources };
