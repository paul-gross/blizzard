// @ts-check
/*
 * The containers-compose sweep — the tooled half of `bzh:frontend-containers-compose`, run inside
 * `web:structural-gate` (`structural-gate.js`'s `main` calls it like any other sweep). It has no
 * exemption list.
 *
 * A container only composes: it reads signals and query results and calls imported functions.
 * Branching, loops, and collection transforms live in a pure `*.model.ts` beside the feature. The
 * sweep resolves each piece with the TypeScript compiler, over every non-spec `.ts` under
 * `projects/` outside the generated `fleet/src/lib/api/`, and reads each container's template with
 * `@angular/compiler`:
 *
 * - **Query-bearing helpers** are a fixed point, read from the source on every run: a top-level
 *   `function inject*` or `const inject* = <arrow | function>` is query-bearing when its body calls,
 *   by bare identifier, one of `TANSTACK_INJECTORS` or another query-bearing helper. A new `inject*`
 *   wrapper is recognized the day it is written; a wrapper named otherwise is not one.
 * - **A container** is a class carrying a `@Component(...)` decorator whose members call a
 *   query-bearing helper by bare identifier.
 * - **The roots** a container's logic is read from, each reported under its own name:
 *   - `computed` — the callback of a `computed()` call;
 *   - `effect` — the callback of an `effect()` or `afterRenderEffect()` call, every function-valued
 *     phase of the latter's object form included;
 *   - `template` — a same-class method, accessor, or function-valued property its template (inline
 *     `template` or `templateUrl`) names on the `this` receiver, or on the implicit one where no
 *     template local (`@let`, a block variable, `#ref`, `let-`) shadows it. A getter and setter
 *     pair are one member;
 *   - `query-option` — a function-valued argument to a call of a query-bearing helper.
 *   A callback is function-valued when written in place, or when it names a `this.<member>` or a
 *   function declared in the same file (a shorthand phase included).
 *   `computed`, `effect`, and `afterRenderEffect` are the identifiers they are imported from
 *   `@angular/core` as (alias-aware); a local function of the same name is not one.
 * - **Deriving** is any of `DERIVING_SYNTAX`, a `.<name>(…)` call named in `TRANSFORMS` (optional
 *   chain included), or a `<Global>.<name>(…)` call named in `STATIC_TRANSFORMS`, anywhere in the
 *   root's subtree, nested arrows included, and in the body of every same-class method, getter,
 *   or function-valued property it reaches through `this.<member>`, followed transitively. `&&`,
 *   `||`, `??`, `?.`, comparisons, template literals, and calls of imported functions are
 *   composition and pass.
 * - **Allowances**, none of which `computed` gets:
 *   - a bare-`return` guard (an `if` with no `else` whose consequent is only `return;`) passes in
 *     the `effect`, `template`, and `query-option` roots;
 *   - every `if` and `switch` passes in the reach of an `effect` root, and of a `template` member
 *     the template names only from event bindings. A member a value position also names keeps only
 *     the guard allowance, and every root that reaches a member judges it under its own.
 *
 * `host` metadata, `@HostListener` methods, and subscription callbacks are not roots.
 *
 * Run through `npm run structural-gate`; this module only exports.
 */

const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const {
  ImplicitReceiver,
  PropertyRead,
  R3TargetBinder,
  SelectorMatcher,
  ThisReceiver,
  TmplAstBoundEvent,
  parseTemplate,
} = require('@angular/compiler');

const ROOT = path.resolve(__dirname, '..');
const PROJECTS_DIR = path.join(ROOT, 'projects');

/** The generated clients, relative to `projects/`; nothing under it is hand-written. */
const GENERATED_API_DIR = 'fleet/src/lib/api/';

/** The TanStack Query injectors every query-bearing helper bottoms out in. */
const TANSTACK_INJECTORS = [
  'injectQuery',
  'injectMutation',
  'injectMutationState',
  'injectInfiniteQuery',
  'injectQueries',
  'injectQueryClient',
];

/** Statement and expression kinds that branch or loop, with the label a report line prints. */
const DERIVING_SYNTAX = new Map([
  [ts.SyntaxKind.IfStatement, 'if'],
  [ts.SyntaxKind.SwitchStatement, 'switch'],
  [ts.SyntaxKind.ConditionalExpression, 'ternary'],
  [ts.SyntaxKind.ForStatement, 'for'],
  [ts.SyntaxKind.ForOfStatement, 'for-of'],
  [ts.SyntaxKind.ForInStatement, 'for-in'],
  [ts.SyntaxKind.WhileStatement, 'while'],
  [ts.SyntaxKind.DoStatement, 'do-while'],
]);

/** Collection-transform method names: a `.<name>(…)` call of one derives. Reordering, slicing, and
 * flattening reshape a collection as much as filtering does, so they count. */
const TRANSFORMS = new Set([
  'filter',
  'map',
  'flatMap',
  'flat',
  'reduce',
  'reduceRight',
  'sort',
  'toSorted',
  'find',
  'findIndex',
  'findLast',
  'findLastIndex',
  'some',
  'every',
  'forEach',
  'reverse',
  'toReversed',
  'slice',
  'splice',
  'toSpliced',
]);

/** Static collection transforms, `<Global>.<name>`: a call of one derives. */
const STATIC_TRANSFORMS = new Set(['Array.from', 'Object.entries', 'Object.keys', 'Object.values', 'Object.fromEntries']);

const HEADER = 'deriving code in containers (bzh:frontend-containers-compose)';

/** @param {string} p */
const toPosix = (p) => p.split(path.sep).join('/');

/** @param {string} rel `projects/`-relative posix path */
function inScope(rel) {
  return (
    rel.endsWith('.ts') &&
    !rel.endsWith('.spec.ts') &&
    !rel.endsWith('.stories.ts') &&
    !rel.endsWith('.d.ts') &&
    !rel.startsWith(GENERATED_API_DIR)
  );
}

/** Every in-scope `.ts` and every `.html` (a container's `templateUrl` target) under
 * `projectsDir`, keyed by `projects/`-relative posix path.
 * @param {string} projectsDir absolute
 * @returns {Map<string, string>}
 */
function readSources(projectsDir) {
  /** @type {Map<string, string>} */
  const sources = new Map();
  /** @param {string} dir */
  const visit = (dir) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      if (entry.name === 'node_modules' || entry.name.startsWith('.')) continue;
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) visit(full);
      else if (entry.isFile()) {
        const rel = toPosix(path.relative(projectsDir, full));
        if (inScope(rel) || rel.endsWith('.html')) sources.set(rel, fs.readFileSync(full, 'utf8'));
      }
    }
  };
  visit(projectsDir);
  return sources;
}

/** @param {string} rel @param {string} source */
const parse = (rel, source) => ts.createSourceFile(rel, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS);

/** Every identifier `node`'s subtree calls bare (`name(…)`, not `x.name(…)`).
 * @param {ts.Node} node
 * @returns {Set<string>}
 */
function bareCalls(node) {
  /** @type {Set<string>} */
  const names = new Set();
  /** @param {ts.Node} n */
  const visit = (n) => {
    if (ts.isCallExpression(n) && ts.isIdentifier(n.expression)) names.add(n.expression.text);
    n.forEachChild(visit);
  };
  visit(node);
  return names;
}

/** The query-bearing `inject*` helpers declared at the top level of `files`: the fixed point grown
 * from `TANSTACK_INJECTORS`.
 * @param {Map<string, ts.SourceFile>} files
 * @returns {Set<string>}
 */
function queryBearingHelpers(files) {
  /** @type {Map<string, Set<string>>} */
  const callsByHelper = new Map();
  /** @param {string} name @param {ts.Node} body */
  const record = (name, body) => {
    const calls = callsByHelper.get(name) ?? new Set();
    for (const c of bareCalls(body)) calls.add(c);
    callsByHelper.set(name, calls);
  };
  for (const sf of files.values()) {
    for (const stmt of sf.statements) {
      if (ts.isFunctionDeclaration(stmt) && stmt.name && stmt.body && stmt.name.text.startsWith('inject')) {
        record(stmt.name.text, stmt.body);
      } else if (ts.isVariableStatement(stmt)) {
        for (const decl of stmt.declarationList.declarations) {
          const init = decl.initializer;
          if (
            ts.isIdentifier(decl.name) &&
            decl.name.text.startsWith('inject') &&
            init &&
            (ts.isArrowFunction(init) || ts.isFunctionExpression(init))
          ) {
            record(decl.name.text, init.body);
          }
        }
      }
    }
  }
  const helpers = new Set(TANSTACK_INJECTORS);
  let grew = true;
  while (grew) {
    grew = false;
    for (const [name, calls] of callsByHelper) {
      if (!helpers.has(name) && [...calls].some((c) => helpers.has(c))) {
        helpers.add(name);
        grew = true;
      }
    }
  }
  return helpers;
}

/** The local names `@angular/core`'s `exported` functions are imported under in `sf`.
 * @param {ts.SourceFile} sf
 * @param {...string} exported
 * @returns {Set<string>}
 */
function coreBindings(sf, ...exported) {
  /** @type {Set<string>} */
  const names = new Set();
  for (const stmt of sf.statements) {
    if (
      !ts.isImportDeclaration(stmt) ||
      !ts.isStringLiteral(stmt.moduleSpecifier) ||
      stmt.moduleSpecifier.text !== '@angular/core'
    )
      continue;
    const bindings = stmt.importClause?.namedBindings;
    if (!bindings || !ts.isNamedImports(bindings)) continue;
    for (const spec of bindings.elements) {
      if (exported.includes((spec.propertyName ?? spec.name).text)) names.add(spec.name.text);
    }
  }
  return names;
}

/** The `@Component(…)` decorator call of `cls`, if it carries one.
 * @param {ts.ClassDeclaration} cls
 * @returns {ts.CallExpression | undefined}
 */
function componentDecorator(cls) {
  for (const { expression } of ts.getDecorators(cls) ?? []) {
    if (
      ts.isCallExpression(expression) &&
      ts.isIdentifier(expression.expression) &&
      expression.expression.text === 'Component'
    )
      return expression;
  }
  return undefined;
}

/** The text of `cls`'s template: the inline `template`, or the `templateUrl` file resolved beside
 * `rel`. `null` when the component declares neither as a literal.
 * @param {ts.CallExpression} decorator
 * @param {string} rel `projects/`-relative posix path of the component
 * @param {Map<string, string>} sources
 * @returns {{ path: string, text: string } | null}
 */
function templateOf(decorator, rel, sources) {
  const [meta] = decorator.arguments;
  if (!meta || !ts.isObjectLiteralExpression(meta)) return null;
  for (const prop of meta.properties) {
    if (!ts.isPropertyAssignment(prop) || !ts.isStringLiteralLike(prop.initializer)) continue;
    const key = prop.name.getText();
    if (key === 'template') return { path: rel, text: prop.initializer.text };
    if (key === 'templateUrl') {
      const target = path.posix.join(path.posix.dirname(rel), prop.initializer.text);
      const text = sources.get(target);
      if (text === undefined) throw new Error(`containers-compose sweep found no template ${target} for ${rel}`);
      return { path: target, text };
    }
  }
  return null;
}

/** The members a template names on the implicit or `this` receiver, split by where it names them:
 * `value` positions (every binding that renders) and `event` bindings.
 * @param {{ path: string, text: string }} template
 */
function templateReferences(template) {
  const parsed = parseTemplate(template.text, template.path);
  if (parsed.errors?.length) {
    throw new Error(`containers-compose sweep could not parse ${template.path}: ${parsed.errors[0].msg}`);
  }
  /** @type {Set<string>} */
  const value = new Set();
  /** @type {Set<string>} */
  const event = new Set();
  // The compiler's own binder decides what a bare name means, so scoping is its, not this walk's.
  const bound = new R3TargetBinder(new SelectorMatcher()).bind({ template: parsed.nodes });
  // A generic walk over the node graph rather than a visitor per node kind, so a binding in a
  // block or declaration kind a later compiler adds is still read. The two visited sets are apart
  // because the parser shares one expression between the halves of a two-way binding, which are a
  // value position and an event binding both.
  const visited = { value: new Set(), event: new Set() };
  /** @param {unknown} node @param {boolean} inEvent */
  const visit = (node, inEvent) => {
    if (typeof node !== 'object' || node === null) return;
    const events = inEvent || node instanceof TmplAstBoundEvent;
    const seen = events ? visited.event : visited.value;
    if (seen.has(node)) return;
    seen.add(node);
    if (
      node instanceof PropertyRead &&
      (node.receiver instanceof ThisReceiver ||
        (node.receiver instanceof ImplicitReceiver && !bound.getExpressionTarget(node)))
    ) {
      (events ? event : value).add(node.name);
    }
    for (const [key, child] of Object.entries(node)) {
      if (!key.endsWith('Span')) visit(child, events);
    }
  };
  visit(parsed.nodes, false);
  return { value, event };
}

/** A class member that runs code: its first declaration, and every body declared under its name (a
 * getter and its setter are two).
 * @typedef {{ at: ts.ClassElement, bodies: ts.Node[] }} Member
 */

/** `cls`'s methods, accessors, and function-valued properties, by member name.
 * @param {ts.ClassDeclaration} cls
 * @returns {Map<string, Member>}
 */
function classMembers(cls) {
  /** @type {Map<string, Member>} */
  const members = new Map();
  for (const m of cls.members) {
    if (!m.name || !(ts.isIdentifier(m.name) || ts.isPrivateIdentifier(m.name))) continue;
    /** @type {ts.Node | undefined} */
    let body;
    if (ts.isMethodDeclaration(m) || ts.isGetAccessorDeclaration(m) || ts.isSetAccessorDeclaration(m)) body = m.body;
    else if (
      ts.isPropertyDeclaration(m) &&
      m.initializer &&
      (ts.isArrowFunction(m.initializer) || ts.isFunctionExpression(m.initializer))
    ) {
      body = m.initializer.body;
    }
    if (!body) continue;
    const member = members.get(m.name.text) ?? { at: m, bodies: [] };
    member.bodies.push(body);
    members.set(m.name.text, member);
  }
  return members;
}

/** An `if` with no `else` whose consequent is only `return;`.
 * @param {ts.Node} n
 */
function isBareReturnGuard(n) {
  if (!ts.isIfStatement(n) || n.elseStatement) return false;
  let then = n.thenStatement;
  if (ts.isBlock(then) && then.statements.length === 1) then = then.statements[0];
  return ts.isReturnStatement(then) && !then.expression;
}

/** What a root's reach passes beyond composition.
 * @typedef {{ guards: boolean, statements: boolean }} Allowance
 */
const FULL = { guards: false, statements: false };
const GUARDED = { guards: true, statements: false };
const CONTROL_FLOW = { guards: true, statements: true };

/** The deriving kinds in `fn`'s subtree, in source order and deduplicated, following every
 * `this.<member>` that names one of `members` once (`seen`), transitively.
 * @param {ts.Node} fn
 * @param {Map<string, Member>} members
 * @param {Allowance} allow
 * @param {Set<string>} seen
 * @param {string} via `''`, or ` via this.<member>` for a followed body
 * @param {string[]} kinds accumulator
 */
function derivingKinds(fn, members, allow, seen = new Set(), via = '', kinds = []) {
  /** @param {string} kind */
  const add = (kind) => {
    if (!kinds.includes(kind + via)) kinds.push(kind + via);
  };
  /** @param {ts.Node} n */
  const admitted = (n) =>
    (allow.statements && (ts.isIfStatement(n) || ts.isSwitchStatement(n))) || (allow.guards && isBareReturnGuard(n));
  /** @param {ts.Node} n */
  const visit = (n) => {
    const syntax = DERIVING_SYNTAX.get(n.kind);
    if (syntax && !admitted(n)) add(syntax);
    if (ts.isCallExpression(n) && ts.isPropertyAccessExpression(n.expression)) {
      const method = n.expression.name.text;
      if (TRANSFORMS.has(method)) add(`.${method}()`);
      const receiver = n.expression.expression;
      if (ts.isIdentifier(receiver) && STATIC_TRANSFORMS.has(`${receiver.text}.${method}`)) {
        add(`${receiver.text}.${method}()`);
      }
    }
    if (ts.isPropertyAccessExpression(n) && n.expression.kind === ts.SyntaxKind.ThisKeyword) {
      const name = n.name.text;
      const member = members.get(name);
      if (member && !seen.has(name)) {
        seen.add(name);
        for (const body of member.bodies) derivingKinds(body, members, allow, seen, ` via this.${name}`, kinds);
      }
    }
    n.forEachChild(visit);
  };
  visit(fn);
  return kinds;
}

/** The name a call is bound to: the nearest enclosing field, variable, property, assignment target,
 * or class member.
 * @param {ts.Node} call
 * @param {ts.SourceFile} sf
 */
function boundName(call, sf) {
  for (let p = call.parent; p; p = p.parent) {
    if (ts.isPropertyDeclaration(p) || ts.isVariableDeclaration(p) || ts.isPropertyAssignment(p))
      return p.name.getText(sf);
    if (ts.isBinaryExpression(p) && p.operatorToken.kind === ts.SyntaxKind.EqualsToken) return p.left.getText(sf);
    if (ts.isConstructorDeclaration(p)) return 'constructor';
    if (ts.isMethodDeclaration(p)) return p.name.getText(sf);
    if (ts.isClassDeclaration(p)) break;
  }
  return '<anonymous>';
}

/** The function `id` names among the declarations of its own file, found lexically; a parameter of
 * the same name, or a declaration that is not a function, ends the search.
 * @param {ts.Identifier} id
 * @returns {ts.Node | undefined}
 */
function localFunction(id) {
  for (let scope = id.parent; scope; scope = scope.parent) {
    if (ts.isFunctionLike(scope) && scope.parameters.some((p) => ts.isIdentifier(p.name) && p.name.text === id.text)) {
      return undefined;
    }
    if (!(ts.isBlock(scope) || ts.isSourceFile(scope) || ts.isModuleBlock(scope) || ts.isCaseOrDefaultClause(scope))) {
      continue;
    }
    for (const stmt of scope.statements) {
      if (ts.isFunctionDeclaration(stmt) && stmt.name?.text === id.text) return stmt;
      if (!ts.isVariableStatement(stmt)) continue;
      for (const { name, initializer } of stmt.declarationList.declarations) {
        if (!ts.isIdentifier(name) || name.text !== id.text) continue;
        return initializer && (ts.isArrowFunction(initializer) || ts.isFunctionExpression(initializer))
          ? initializer
          : undefined;
      }
    }
  }
  return undefined;
}

/** The code `node` runs when handed over as a callback: a function written in place, a
 * `this.<member>` naming one of `members`, or a same-file function named bare. `undefined` otherwise.
 * @param {ts.Node} node
 * @param {Map<string, Member>} members
 * @returns {ts.Node | undefined}
 */
function callbackOf(node, members) {
  if (ts.isArrowFunction(node) || ts.isFunctionExpression(node) || ts.isMethodDeclaration(node)) return node;
  if (ts.isIdentifier(node)) return localFunction(node);
  if (
    ts.isPropertyAccessExpression(node) &&
    node.expression.kind === ts.SyntaxKind.ThisKeyword &&
    members.has(node.name.text)
  ) {
    return node;
  }
  return undefined;
}

/** The functions an `effect()`/`afterRenderEffect()` argument runs: itself, or each function-valued
 * phase of the object form.
 * @param {ts.Expression} arg
 * @param {Map<string, Member>} members
 * @returns {ts.Node[]}
 */
function effectCallbacks(arg, members) {
  /** @type {ts.Node[]} */
  const handed = ts.isObjectLiteralExpression(arg)
    ? arg.properties.map((prop) => {
        if (ts.isPropertyAssignment(prop)) return prop.initializer;
        return ts.isShorthandPropertyAssignment(prop) ? prop.name : prop;
      })
    : [arg];
  return handed.flatMap((node) => callbackOf(node, members) ?? []);
}

/** The deriving roots of one container class, as `{ pos, text }` findings.
 * @param {ts.ClassDeclaration} cls
 * @param {ts.CallExpression} decorator
 * @param {string} rel
 * @param {ts.SourceFile} sf
 * @param {Set<string>} helpers
 * @param {Map<string, string>} sources
 */
function containerFindings(cls, decorator, rel, sf, helpers, sources) {
  const computed = coreBindings(sf, 'computed');
  const effects = coreBindings(sf, 'effect', 'afterRenderEffect');
  const members = classMembers(cls);
  /** @type {{ pos: number, text: string }[]} */
  const findings = [];
  /** @param {ts.Node} at @param {string} root @param {string} name @param {string[]} kinds */
  const report = (at, root, name, kinds) => {
    if (kinds.length === 0) return;
    findings.push({ pos: at.getStart(sf), text: `${root} ${name}: ${kinds.join(', ')}` });
  };

  /** @param {ts.Node} n */
  const visitCalls = (n) => {
    if (ts.isCallExpression(n) && ts.isIdentifier(n.expression)) {
      const callee = n.expression.text;
      const [first] = n.arguments;
      if (computed.has(callee) && first) {
        report(n, 'computed', boundName(n, sf), derivingKinds(callbackOf(first, members) ?? first, members, FULL));
      } else if (effects.has(callee) && first) {
        const kinds = effectCallbacks(first, members).flatMap((fn) => derivingKinds(fn, members, CONTROL_FLOW));
        report(n, 'effect', boundName(n, sf), [...new Set(kinds)]);
      } else if (helpers.has(callee)) {
        const kinds = n.arguments
          .flatMap((arg) => callbackOf(arg, members) ?? [])
          .flatMap((fn) => derivingKinds(fn, members, GUARDED));
        report(n, 'query-option', `${callee} (${boundName(n, sf)})`, [...new Set(kinds)]);
      }
    }
    n.forEachChild(visitCalls);
  };
  cls.forEachChild(visitCalls);

  const template = templateOf(decorator, rel, sources);
  if (template) {
    const { value, event } = templateReferences(template);
    for (const [name, { at, bodies }] of members) {
      if (!(value.has(name) || event.has(name))) continue;
      const allow = value.has(name) ? GUARDED : CONTROL_FLOW;
      const seen = new Set([name]);
      /** @type {string[]} */
      const kinds = [];
      for (const body of bodies) derivingKinds(body, members, allow, seen, '', kinds);
      report(at, 'template', name, kinds);
    }
  }
  return findings;
}

/** Deriving roots in container classes across `sources`, one report line each.
 * @param {Map<string, string>} sources `projects/`-relative posix path → text: in-scope `.ts`, plus
 *   the `.html` templates they name
 * @returns {string[]}
 */
function derivingContainerLines(sources) {
  /** @type {Map<string, ts.SourceFile>} */
  const files = new Map();
  for (const [rel, source] of sources) if (rel.endsWith('.ts')) files.set(rel, parse(rel, source));
  const helpers = queryBearingHelpers(files);
  /** @type {string[]} */
  const lines = [];
  for (const [rel, sf] of [...files].sort(([a], [b]) => a.localeCompare(b))) {
    /** @param {ts.Node} node */
    const visitClasses = (node) => {
      if (ts.isClassDeclaration(node) && [...bareCalls(node)].some((c) => helpers.has(c))) {
        const decorator = componentDecorator(node);
        if (decorator) {
          const findings = containerFindings(node, decorator, rel, sf, helpers, sources);
          for (const { pos, text } of findings.sort((a, b) => a.pos - b.pos)) {
            lines.push(`  projects/${rel}:${sf.getLineAndCharacterOfPosition(pos).line + 1} ${text}`);
          }
        }
      }
      node.forEachChild(visitClasses);
    };
    visitClasses(sf);
  }
  return lines;
}

/** Deriving roots in container classes under `projects/`, one report line each.
 * @param {string} [projectsDir] absolute
 * @returns {string[]}
 */
function containersComposeViolations(projectsDir = PROJECTS_DIR) {
  return derivingContainerLines(readSources(projectsDir));
}

/** Seeded sources for the self-test, `projects/`-relative path → text. */
const SEEDED_SOURCES = {
  'app/src/rows.query.ts': `
import { injectQuery } from '@tanstack/angular-query-experimental';
export function injectRowsQuery() { return injectQuery(() => ({ queryKey: ['rows'] })); }
`,
  'app/src/row-lookup.ts': `
import { computed } from '@angular/core';
import { injectRowsQuery } from './rows.query';
export const injectRowLookup = function () {
  const rows = injectRowsQuery();
  return computed(() => (rows.data() ?? []).map((r) => r.id));
};
export const injectClock = () => Date.now();
`,
  'app/src/kinds.ts': `
import { Component, computed } from '@angular/core';
import { injectRowsQuery } from './rows.query';
@Component({ selector: 'app-kinds', template: '' })
export class Kinds {
  readonly query = injectRowsQuery();
  readonly a = computed(() => { if (this.query.isPending()) return 1; return 2; });
  readonly b = computed(() => { switch (this.query.status()) { default: return 1; } });
  readonly c = computed(() => (this.query.isPending() ? 1 : 2));
  readonly d = computed(() => { let n = 0; for (let i = 0; i < 3; i++) n += i; return n; });
  readonly e = computed(() => { let n = 0; for (const x of [1]) n += x; return n; });
  readonly f = computed(() => { let n = ''; for (const k in {}) n += k; return n; });
  readonly g = computed(() => { let n = 0; while (n < 3) n++; return n; });
  readonly h = computed(() => { let n = 0; do n++; while (n < 3); return n; });
  readonly i = computed(() => this.query.data()?.filter((r) => r.live));
  readonly j = computed(() => this.query.data()!.items.toSorted());
  readonly k = computed(() => [1].map((x) => [x].find((y) => (y ? y : 0))));
  readonly l = computed<number>(() => (this.query.isPending() ? 1 : 2));
  readonly m = computed(() => { const xs = this.query.data()!.items; return [xs.filter(f), xs.map(f), xs.flatMap(f), xs.reduce(f), xs.reduceRight(f), xs.sort(f), xs.toSorted(f), xs.find(f), xs.findIndex(f), xs.findLast(f), xs.findLastIndex(f), xs.some(f), xs.every(f), xs.forEach(f)]; });
  readonly n = computed(() => { const xs = this.query.data()!.items; return [xs.flat(), xs.reverse(), xs.toReversed(), xs.slice(1), xs.splice(1), xs.toSpliced(1), Array.from(xs, f), Object.entries(xs), Object.keys(xs), Object.values(xs), Object.fromEntries(xs)]; });
}
`,
  'app/src/composing.ts': `
import { Component, computed as derive } from '@angular/core';
import { asyncState } from 'fleet/core';
import { injectRowsQuery } from './rows.query';
@Component({ selector: 'app-composing', template: '' })
export class Composing {
  readonly query = injectRowsQuery();
  readonly pending = signal(false);
  readonly state = derive(() => asyncState(this.query, (this.query.data() ?? []).length === 0));
  readonly fallback = derive(() => this.query.data() ?? this.pending());
  readonly logic = derive(() => (this.pending() && this.query.isError()) || this.query.data()?.done === true);
  readonly label = derive(() => \`\${this.query.data()?.title} (\${this.pending()})\`);
  readonly viaHelper = derive(() => this.helper());
  readonly viaChain = derive(() => this.first());
  readonly viaGetter = derive(() => this.choice);
  readonly viaArrow = derive(() => this.arrow(1));
  readonly recursive = derive(() => this.loop(3));
  readonly signalRead = derive(() => this.pending());
  unreferenced(): number { return this.pending() ? 1 : 2; }
  private helper(): number { return this.pending() ? 1 : 2; }
  private first(): number { return this.second(); }
  private second(): number { if (this.pending()) return 1; return 2; }
  private get choice(): number { return this.query.data()?.items.some(Boolean) ? 1 : 0; }
  private readonly arrow = (n: number) => [n].filter(Boolean);
  private loop(n: number): number { return this.loop(n - 1) + this.loop(n - 2); }
}
`,
  'app/src/effects.ts': `
import { Component, afterRenderEffect, effect as react } from '@angular/core';
import { injectRowsQuery } from './rows.query';
@Component({ selector: 'app-effects', template: '' })
export class Effects {
  readonly query = injectRowsQuery();
  readonly sync = react(() => { this.pick(this.query.data()!.map((r) => r.id)); });
  readonly choose = react(() => this.pick(this.query.isPending() ? [] : [1]));
  readonly admitted = react(() => { if (this.query.isPending()) { this.pick([]); } else { this.pick([1]); } switch (this.query.status()) { default: this.pick([]); } });
  readonly phased = afterRenderEffect({ earlyRead: () => this.query.data()!.slice(1), write: () => { if (this.query.isError()) return; } });
  constructor() {
    react(() => this.viaMember());
    afterRenderEffect(() => { for (const id of [1]) this.pick([id]); });
  }
  private pick(ids: number[]) { if (ids.length > 0) this.query.refetch(); }
  private viaMember() { return this.query.data()!.find(Boolean); }
}
`,
  'app/src/inline.ts': `
import { Component } from '@angular/core';
import { injectRowsQuery } from './rows.query';
@Component({
  selector: 'app-inline',
  template: \`
    <p [title]="title()">{{ this.heading }}</p>
    @if (mixed()) { <button (click)="mixed()">m</button> }
    @for (row of rows(); track key(row)) { <i (click)="guarded(); admitted(row); choosing(row); reaching()"></i> }
    <p>{{ other.foreign() }} {{ guardedValue() }}</p>
  \`,
})
export class Inline {
  readonly query = injectRowsQuery();
  title() { return this.query.isPending() ? 'a' : 'b'; }
  get heading() { return this.query.data()?.filter(Boolean); }
  mixed() { if (this.query.isPending()) this.query.refetch(); return true; }
  readonly rows = () => this.query.data()!.toSorted();
  key(row: number) { if (row) { return row; } return 0; }
  guarded() { if (this.query.isPending()) return; if (this.query.isError()) { return; } this.query.refetch(); }
  admitted(row: number) { if (row) this.query.refetch(); switch (row) { default: this.query.refetch(); } }
  choosing(row: number) { if (row) this.pick(row ? 1 : 2); }
  reaching() { this.narrow(); }
  guardedValue() { if (this.query.isPending()) return; return 1; }
  foreign() { return this.query.isPending() ? 1 : 2; }
  unreferenced() { return this.query.isPending() ? 1 : 2; }
  private pick(n: number) { return n; }
  private narrow() { return this.query.data()!.some(Boolean); }
}
`,
  'app/src/external.ts': `
import { Component } from '@angular/core';
import { injectRowsQuery } from './rows.query';
@Component({ selector: 'app-external', templateUrl: './external.html' })
export class External {
  readonly query = injectRowsQuery();
  label() { if (this.query.isPending()) return 'a'; return 'b'; }
  save() { if (this.query.isError()) this.query.refetch(); }
}
`,
  'app/src/external.html': `
<button (click)="save()">{{ label() }}</button>
`,
  'app/src/two-way.ts': `
import { Component } from '@angular/core';
import { injectRowsQuery } from './rows.query';
@Component({ selector: 'app-two-way', template: '<app-field [(value)]="draft" />' })
export class TwoWay {
  readonly query = injectRowsQuery();
  get draft() { if (this.query.isPending()) return 'a'; return 'b'; }
}
`,
  'app/src/locals.ts': `
import { Component } from '@angular/core';
import { injectRowsQuery } from './rows.query';
@Component({
  selector: 'app-locals',
  template: \`
    @let st = 1; {{ st }} <input #ref /> {{ ref.value }}
    @for (row of rows; track row; let i = $index) { {{ row }} {{ i }} }
    @if (rows; as found) { {{ found }} } <ng-template let-item="x" let-own="y">{{ item }} {{ this.own }}</ng-template>
  \`,
})
export class Locals {
  readonly query = injectRowsQuery();
  st() { return this.query.isPending() ? 1 : 2; }
  ref() { return this.query.isPending() ? 1 : 2; }
  row() { return this.query.isPending() ? 1 : 2; }
  i() { return this.query.isPending() ? 1 : 2; }
  found() { return this.query.isPending() ? 1 : 2; }
  item() { return this.query.isPending() ? 1 : 2; }
  own() { return this.query.isPending() ? 1 : 2; }
}
`,
  'app/src/accessors.ts': `
import { Component } from '@angular/core';
import { injectRowsQuery } from './rows.query';
@Component({ selector: 'app-accessors', template: '{{ paired }} <app-field [(value)]="written" /> {{ over(1) }}' })
export class Accessors {
  readonly query = injectRowsQuery();
  get paired() { return this.query.isPending() ? 1 : 2; }
  set paired(next: number) { this.query.refetch(); }
  get written() { return 1; }
  set written(next: number) { if (next) this.query.refetch(); }
  over(n: number): number;
  over(n: number) { return n ? 1 : 2; }
}
`,
  'app/src/named.ts': `
import { Component, afterRenderEffect, computed, effect } from '@angular/core';
import { injectRowsQuery } from './rows.query';
const mapped = () => [1].map(Number);
function sliced() { return [1].slice(1); }
@Component({ selector: 'app-named', template: '' })
export class Named {
  readonly query = injectRowsQuery();
  readonly derived = computed(mapped);
  readonly options = injectRowsQuery(sliced);
  constructor() {
    const write = () => [1].filter(Boolean);
    const run = () => [1].some(Boolean);
    afterRenderEffect({ write });
    afterRenderEffect({ read: sliced });
    effect(run);
    ((run: () => void) => effect(run))(() => {});
  }
}
`,
  'app/src/options.ts': `
import { Component } from '@angular/core';
import { injectRowsQuery } from './rows.query';
import { injectRowLookup } from './row-lookup';
@Component({ selector: 'app-options', template: '' })
export class Options {
  readonly flag = signal(false);
  readonly a = injectRowsQuery(() => (this.flag() ? 1 : null));
  readonly b = injectRowLookup(() => { if (!this.flag()) return; return this.flag(); });
  readonly c = injectRowsQuery(this.ids);
  readonly d = injectRowsQuery(() => { if (this.flag()) { return 1; } return 2; });
  private readonly ids = () => [1].map(Number);
}
`,
  'app/src/presentational-template.ts': `
import { Component, input } from '@angular/core';
@Component({ selector: 'app-presentational-template', template: '{{ label() }}' })
export class PresentationalTemplate {
  readonly busy = input(false);
  label() { return this.busy() ? 'busy' : 'idle'; }
}
`,
  'app/src/wrapped.ts': `
import { Component, computed } from '@angular/core';
import { injectRowLookup } from './row-lookup';
@Component({ selector: 'app-wrapped', template: '' })
export class Wrapped {
  readonly ids = injectRowLookup();
  readonly first = computed(() => this.ids().find(Boolean));
}
`,
  'app/src/presentational.ts': `
import { Component, computed, input } from '@angular/core';
import { injectClock } from './row-lookup';
@Component({ selector: 'app-presentational', template: '' })
export class Presentational {
  readonly now = injectClock();
  readonly busy = input(false);
  readonly label = computed(() => (this.busy() ? 'busy' : 'idle'));
}
`,
  'app/src/service.ts': `
import { Injectable, computed } from '@angular/core';
import { injectRowsQuery } from './rows.query';
@Injectable({ providedIn: 'root' })
export class RowsService {
  readonly query = injectRowsQuery();
  readonly ids = computed(() => (this.query.data() ?? []).map((r) => r.id));
}
`,
  'app/src/local-computed.ts': `
import { Component, computed as ngComputed, signal } from '@angular/core';
import { injectRowsQuery } from './rows.query';
const computed = <T>(fn: () => T) => fn;
@Component({ selector: 'app-local', template: '' })
export class LocalComputed {
  readonly query = injectRowsQuery();
  readonly label = computed(() => (this.query.isPending() ? 'a' : 'b'));
  readonly data = ngComputed(() => this.query.data());
  readonly mode = signal(this.query.isPending() ? 'a' : 'b');
}
`,
  'app/src/foreign-computed.ts': `
import { Component } from '@angular/core';
import { computed } from 'signal-polyfill';
import { injectRowsQuery } from './rows.query';
@Component({ selector: 'app-foreign', template: '' })
export class ForeignComputed {
  readonly query = injectRowsQuery();
  readonly label = computed(() => (this.query.isPending() ? 'a' : 'b'));
}
`,
  'app/src/kinds.spec.ts': `
import { Component, computed } from '@angular/core';
import { injectRowsQuery } from './rows.query';
@Component({ selector: 'app-spec-host', template: '' })
class SpecHost {
  readonly query = injectRowsQuery();
  readonly label = computed(() => (this.query.isPending() ? 'a' : 'b'));
}
`,
  'app/src/kinds.stories.ts': `
import { Component, computed } from '@angular/core';
import { injectRowsQuery } from './rows.query';
@Component({ selector: 'app-story-host', template: '' })
class StoryHost {
  readonly query = injectRowsQuery();
  readonly label = computed(() => (this.query.isPending() ? 'a' : 'b'));
}
`,
  'fleet/src/lib/api/hub/sdk.gen.ts': `
import { Component, computed } from '@angular/core';
import { injectQuery } from '@tanstack/angular-query-experimental';
@Component({ selector: 'gen', template: '' })
export class Generated {
  readonly query = injectQuery(() => ({}));
  readonly label = computed(() => (this.query.isPending() ? 'a' : 'b'));
}
`,
};

/** The exact report the seeded sources must produce. */
const SEEDED_EXPECTED = [
  '  projects/app/src/accessors.ts:6 template paired: ternary',
  '  projects/app/src/accessors.ts:8 template written: if',
  '  projects/app/src/accessors.ts:11 template over: ternary',
  '  projects/app/src/composing.ts:12 computed viaHelper: ternary via this.helper',
  '  projects/app/src/composing.ts:13 computed viaChain: if via this.second',
  '  projects/app/src/composing.ts:14 computed viaGetter: ternary via this.choice, .some() via this.choice',
  '  projects/app/src/composing.ts:15 computed viaArrow: .filter() via this.arrow',
  '  projects/app/src/effects.ts:6 effect sync: .map()',
  '  projects/app/src/effects.ts:7 effect choose: ternary',
  '  projects/app/src/effects.ts:9 effect phased: .slice()',
  '  projects/app/src/effects.ts:11 effect constructor: .find() via this.viaMember',
  '  projects/app/src/effects.ts:12 effect constructor: for-of',
  '  projects/app/src/external.ts:6 template label: if',
  '  projects/app/src/inline.ts:14 template title: ternary',
  '  projects/app/src/inline.ts:15 template heading: .filter()',
  '  projects/app/src/inline.ts:16 template mixed: if',
  '  projects/app/src/inline.ts:17 template rows: .toSorted()',
  '  projects/app/src/inline.ts:18 template key: if',
  '  projects/app/src/inline.ts:21 template choosing: ternary',
  '  projects/app/src/inline.ts:22 template reaching: .some() via this.narrow',
  '  projects/app/src/kinds.ts:6 computed a: if',
  '  projects/app/src/kinds.ts:7 computed b: switch',
  '  projects/app/src/kinds.ts:8 computed c: ternary',
  '  projects/app/src/kinds.ts:9 computed d: for',
  '  projects/app/src/kinds.ts:10 computed e: for-of',
  '  projects/app/src/kinds.ts:11 computed f: for-in',
  '  projects/app/src/kinds.ts:12 computed g: while',
  '  projects/app/src/kinds.ts:13 computed h: do-while',
  '  projects/app/src/kinds.ts:14 computed i: .filter()',
  '  projects/app/src/kinds.ts:15 computed j: .toSorted()',
  '  projects/app/src/kinds.ts:16 computed k: .map(), .find(), ternary',
  '  projects/app/src/kinds.ts:17 computed l: ternary',
  '  projects/app/src/kinds.ts:18 computed m: .filter(), .map(), .flatMap(), .reduce(), .reduceRight(), .sort(), .toSorted(), .find(), .findIndex(), .findLast(), .findLastIndex(), .some(), .every(), .forEach()',
  '  projects/app/src/kinds.ts:19 computed n: .flat(), .reverse(), .toReversed(), .slice(), .splice(), .toSpliced(), Array.from(), Object.entries(), Object.keys(), Object.values(), Object.fromEntries()',
  '  projects/app/src/locals.ts:19 template own: ternary',
  '  projects/app/src/named.ts:8 computed derived: .map()',
  '  projects/app/src/named.ts:9 query-option injectRowsQuery (options): .slice()',
  '  projects/app/src/named.ts:13 effect constructor: .filter()',
  '  projects/app/src/named.ts:14 effect constructor: .slice()',
  '  projects/app/src/named.ts:15 effect constructor: .some()',
  '  projects/app/src/options.ts:7 query-option injectRowsQuery (a): ternary',
  '  projects/app/src/options.ts:9 query-option injectRowsQuery (c): .map() via this.ids',
  '  projects/app/src/options.ts:10 query-option injectRowsQuery (d): if',
  '  projects/app/src/two-way.ts:6 template draft: if',
  '  projects/app/src/wrapped.ts:6 computed first: .find()',
];

/** Prove the sweep against seeded in-memory sources, scoped as the tree walk scopes them: every
 * deriving kind flags, a typed `computed<T>()` included, a `this.<member>` reach is followed
 * transitively from each root and terminates, a project-local wrapper makes a container, each root
 * flags (an inline, a `templateUrl`, and a two-way binding, an aliased `effect`, every phase of an
 * object-form `afterRenderEffect`, a callback named rather than written in place, a setter, each
 * member once whatever its declarations), and a member named from a value position and an event binding
 * both loses the statement allowance. Composition, a bare-`return` guard, an `if`/`switch` in an effect or an
 * event-only member, a member no template names or only a template local shadows, presentational components, non-component
 * classes, a local or foreign `computed`, specs, stories, and the generated clients all pass
 * (`bzh:case-pins-its-own-name`). */
function assertContainersComposeDetectorWorks() {
  /** @type {Map<string, string>} */
  const sources = new Map();
  for (const [rel, source] of Object.entries(SEEDED_SOURCES)) {
    if (inScope(rel) || rel.endsWith('.html')) sources.set(rel, source.replace(/^\n/, ''));
  }
  const found = derivingContainerLines(sources);
  const missed = SEEDED_EXPECTED.filter((line) => !found.includes(line));
  const extra = found.filter((line) => !SEEDED_EXPECTED.includes(line));
  extra.push(...found.filter((line, at) => found.indexOf(line) !== at));
  if (missed.length > 0 || extra.length > 0) {
    throw new Error(
      'containers-compose sweep disagreed with its seeded violations:\n' +
        missed.map((line) => `  missed:${line}`).join('\n') +
        (missed.length > 0 && extra.length > 0 ? '\n' : '') +
        extra.map((line) => `  extra:${line}`).join('\n'),
    );
  }
  // The `this.own` must-catch holds only while a template local shares the name: read bare, it must be shadowed.
  const locals = 'app/src/locals.ts';
  const bare = new Map(sources).set(locals, /** @type {string} */ (sources.get(locals)).replace('this.own', 'own'));
  if (derivingContainerLines(bare).some((line) => line.includes(' template own:'))) {
    throw new Error('containers-compose sweep seed has no template local shadowing `own`');
  }
  const helpers = queryBearingHelpers(
    new Map([...sources].filter(([rel]) => rel.endsWith('.ts')).map(([rel, s]) => [rel, parse(rel, s)])),
  );
  for (const name of ['injectRowsQuery', 'injectRowLookup']) {
    if (!helpers.has(name)) throw new Error(`containers-compose sweep missed the query-bearing helper ${name}`);
  }
  if (helpers.has('injectClock')) throw new Error('containers-compose sweep took injectClock for query-bearing');
}

module.exports = {
  CONTAINERS_COMPOSE_HEADER: HEADER,
  assertContainersComposeDetectorWorks,
  containersComposeViolations,
};
