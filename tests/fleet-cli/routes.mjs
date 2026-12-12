// Inspect the actual reusable workflow graph; no GitHub API, branch or credential required.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import yaml from 'yaml';
function jobs(name) { return yaml.parse(fs.readFileSync(`.github/workflows/${name}.yml`, 'utf8')).jobs; }
const pr = jobs('pr');
const release = jobs('release');
const upper = jobs('upper-tiers');
const isolation = jobs('isolation-cross-check');
const repo = jobs('gate')['repo-checks'];
const hotfix = "${{ github.base_ref == 'master' && startsWith(github.head_ref, 'hotfix/') && github.event.pull_request.head.repo.full_name == github.repository }}";
for (const job of ['gate', 'upper-tiers']) {
  assert.equal(pr[job].uses, `./.github/workflows/${job}.yml`);
  assert.equal(pr[job].with.lint_only, hotfix);
  assert.equal(jobs('push')[job].uses, pr[job].uses);
  assert.equal(release[job].uses, pr[job].uses);
}
assert.equal(upper['mock-ref'].if, '${{ !inputs.lint_only }}');
assert(upper['crash-sweep'].needs.includes('mock-ref'));
assert.deepEqual(upper['service-playwright'].strategy.matrix.shard,[1,2,3,4,5,6]);
assert(Object.values(release).some(job => ['isolation-cross-check','gate','upper-tiers'].every(id => job.needs?.includes(id))));
assert.deepEqual(isolation.compare.needs,['declared','raised']);
assert(isolation.compare.steps.some(step => step.run?.includes('cross-check.ts reports/declared/report.json reports/raised/report.json')));
assert.equal(repo.name,'spec drift + change notes + flag lifecycle + dprint');
assert(!repo.if);
for (const job of [repo,upper['service-playwright'],isolation.declared,isolation.raised]) {
  const run = job.steps.findIndex(s => job===repo ? s.run==='./scripts/fleet-cli-check full' : /mise run playwright(?:-shard)? -- --project/.test(s.run));
  assert(run>0 && !job.steps[run].if, job.name);
  const before = job.steps.slice(0,run);
  for (const pattern of ['resolve-mock-ref','mise-action','setup-uv','uv sync','blizzard-mock && uv sync','npm ci','rustup show active-toolchain','./scripts/fleet-cli-setup']) {
    assert(before.some(s => (s.run ?? s.uses ?? '').includes(pattern)), `${job.name}: missing ${pattern}`);
  }
  assert(!before.find(s=>s.run?.includes('./scripts/fleet-cli-setup')).if);
}
assert.match(fs.readFileSync('scripts/ci-gate.sh','utf8'),/^step "Fleet client acceptance .*"\n\.\/scripts\/fleet-cli-check full$/m);
