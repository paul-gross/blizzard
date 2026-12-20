import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import type { ChunkArtifact } from './artifact.model';
import { formatAbsolute } from '../../core/when';
import {
  assetChunkArtifact,
  bounceChunkArtifact,
  commitChunkArtifact,
  deltaChunkArtifact,
  surveyChunkArtifact,
} from 'fleet/testing';
import { ChunkArtifactBody } from './chunk-artifact-body';
import { parseBounceEnvelope } from './parse-bounce-envelope';

const ASSET: ChunkArtifact = assetChunkArtifact({
  epoch: 1,
  key: 'plan',
  name: 'plan',
  node_id: 'nd_build',
  node_name: 'build',
  recorded_at: '2026-07-13T00:00:01Z',
  content: 'the plan',
});

/** A dot-joined line's parts as read, its own dots and joiners left out. */
function joined(join: Element): string[] {
  return Array.from(join.querySelectorAll(':scope > .part')).map((part) => part.textContent!.replace(/\u2060·$/, '').replace(/\s+/g, ' ').trim());
}

describe('ChunkArtifactBody', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [ChunkArtifactBody],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
  });

  it("carries the full local datetime as the recency stamp's tooltip, not the raw ISO instant (issue #175)", async () => {
    const fixture = TestBed.createComponent(ChunkArtifactBody);
    fixture.componentRef.setInput('artifact', ASSET);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    const stamp = el.querySelector('.a-when');
    expect(stamp?.getAttribute('title')).toBe(formatAbsolute(ASSET.recorded_at));
    expect(stamp?.getAttribute('title')).not.toBe(ASSET.recorded_at);
  });

  it('renders no when stamp, and so no title, when the artifact carries no recorded_at', async () => {
    const fixture = TestBed.createComponent(ChunkArtifactBody);
    fixture.componentRef.setInput('artifact', { ...ASSET, recorded_at: null });
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('.a-when')).toBeNull();
  });

  it('omits an asset’s content in summary mode, keeping the head (issue #160)', async () => {
    const fixture = TestBed.createComponent(ChunkArtifactBody);
    fixture.componentRef.setInput('artifact', ASSET);
    fixture.componentRef.setInput('body', 'summary');
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="artifact-content"]')).toBeNull();
    expect(el.querySelector('[data-testid="artifact-key"]')?.textContent).toBe('plan');
  });

  it('renders the full asset content by default', async () => {
    const fixture = TestBed.createComponent(ChunkArtifactBody);
    fixture.componentRef.setInput('artifact', ASSET);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="artifact-content"]')?.textContent).toBe('the plan');
  });

  it('keeps a git_commit’s ref line in summary mode', async () => {
    const commit: ChunkArtifact = commitChunkArtifact({
      epoch: 1,
      key: 'deliver.commit',
      name: 'commit',
      node_id: 'nd_deliver',
      node_name: 'deliver',
      repo: 'acme/widget',
      branch_name: 'feat/widget',
      branch_url: null,
      commit_hash: 'c1',
      recorded_at: null,
    });
    const fixture = TestBed.createComponent(ChunkArtifactBody);
    fixture.componentRef.setInput('artifact', commit);
    fixture.componentRef.setInput('body', 'summary');
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="artifact-ref"]')?.textContent).toContain('acme/widget');
  });

  it('heads the artifact with its key, then its kind', async () => {
    const fixture = TestBed.createComponent(ChunkArtifactBody);
    fixture.componentRef.setInput('artifact', ASSET);
    await fixture.whenStable();
    const head = (fixture.nativeElement as HTMLElement).querySelector('.a-head')!;

    expect(joined(head.querySelector('fleet-kit-dot-join')!)).toEqual([ASSET.key, ASSET.kind as string]);
  });

  it('renders an unknown kind by its raw name without treating it as a commit', async () => {
    const fixture = TestBed.createComponent(ChunkArtifactBody);
    fixture.componentRef.setInput('artifact', assetChunkArtifact({ kind: { kind: 'unknown', raw: 'future-kind' } }));
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('.a-kind')?.textContent).toContain('future-kind');
    expect(el.querySelector('[data-testid="artifact-ref"]')).toBeNull();
  });

  describe('a git_commit ref line', () => {
    it.each([
      ['acme/widget', 'feat/widget', ['acme/widget', 'feat/widget @ abc1234']],
      ['acme/widget', null, ['acme/widget @ abc1234']],
    ])('puts the commit after the last of repo and branch: %s, %s', async (repo, branch_name, parts) => {
      const fixture = TestBed.createComponent(ChunkArtifactBody);
      fixture.componentRef.setInput('artifact', { ...ASSET, kind: 'git_commit', repo, branch_name, branch_url: null, commit_hash: 'abc1234def5678' });
      await fixture.whenStable();
      const line = (fixture.nativeElement as HTMLElement).querySelector('[data-testid="artifact-ref"] fleet-kit-dot-join')!;
      expect(joined(line)).toEqual(parts);
    });

    const LINKED: ChunkArtifact = commitChunkArtifact({
      key: 'deliver.commit',
      repo: 'acme/widget',
      branch_name: 'feat/widget',
      branch_url: 'https://example.test/acme/widget/tree/feat/widget',
      commit_hash: '0123456789abcdef0123456789abcdef01234567',
      recorded_at: null,
    });

    async function render(body: 'full' | 'summary'): Promise<HTMLElement> {
      const fixture = TestBed.createComponent(ChunkArtifactBody);
      fixture.componentRef.setInput('artifact', LINKED);
      fixture.componentRef.setInput('body', body);
      await fixture.whenStable();
      return fixture.nativeElement as HTMLElement;
    }

    it('shows the commit as its first seven characters, the full hash in its title', async () => {
      const commit = (await render('full')).querySelector('.a-commit');
      expect(commit?.textContent?.trim()).toBe('@ 0123456');
      expect(commit?.querySelector('[fleetKitRef]')?.getAttribute('title')).toBe(LINKED.commit_hash);
    });

    it('links the branch out in full mode', async () => {
      const branch = (await render('full')).querySelector('[data-testid="artifact-branch"]');
      expect(branch?.tagName).toBe('A');
      expect(branch?.getAttribute('href')).toBe(LINKED.branch_url);
    });

    it('names the branch as plain text in summary mode, since a summary sits inside its row’s own link', async () => {
      const el = await render('summary');
      const branch = el.querySelector('[data-testid="artifact-branch"]');
      expect(branch?.tagName).toBe('SPAN');
      expect(branch?.textContent?.trim()).toBe('feat/widget');
      expect(el.querySelector('a')).toBeNull();
    });
  });

  it('renders a FindingDelta-shaped asset structurally through ChunkArtifactDelta instead of the verbatim pre', async () => {
    const delta: ChunkArtifact = {
      ...ASSET,
      key: 'reconcile.delta.2',
      content: JSON.stringify({
        scope: 'runner-daemon',
        findings: [{ op: 'add', class: 'wide-seam', locus: 'a.py:1', summary: 'seam too wide' }],
      }),
    };
    const fixture = TestBed.createComponent(ChunkArtifactBody);
    fixture.componentRef.setInput('artifact', delta);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="artifact-content"]')).toBeNull();
    expect(el.querySelector('[data-testid="artifact-delta"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="artifact-delta-added"]')?.textContent).toContain('wide-seam');
  });

  it('renders a survey-shaped asset through ChunkArtifactSurvey, not as a delta and not verbatim', async () => {
    const survey: ChunkArtifact = {
      ...ASSET,
      key: 'survey.survey.1',
      content: JSON.stringify({
        scope: 'runner-daemon',
        revisions: { blizzard: 'abc123' },
        measurement: '225 Python files swept',
        candidates: [{ ref: 'F1', class: 'wide-seam', locus: 'a.py:1', summary: 'seam too wide' }],
      }),
    };
    const fixture = TestBed.createComponent(ChunkArtifactBody);
    fixture.componentRef.setInput('artifact', survey);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="artifact-survey"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="artifact-survey-candidates"]')?.textContent).toContain('wide-seam');
    // The head the two shapes share must not make a survey read as a delta.
    expect(el.querySelector('[data-testid="artifact-delta"]')).toBeNull();
    expect(el.querySelector('[data-testid="artifact-content"]')).toBeNull();
  });

  it('falls back to the verbatim pre for JSON matching neither garden shape', async () => {
    const config: ChunkArtifact = {
      ...ASSET,
      key: 'settings',
      content: JSON.stringify({ scope: 'runner-daemon', revisions: { blizzard: 'abc123' } }),
    };
    const fixture = TestBed.createComponent(ChunkArtifactBody);
    fixture.componentRef.setInput('artifact', config);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="artifact-delta"]')).toBeNull();
    expect(el.querySelector('[data-testid="artifact-survey"]')).toBeNull();
    expect(el.querySelector('[data-testid="artifact-content"]')?.textContent).toContain('revisions');
  });

  it('falls back to the verbatim pre for a delta-shaped asset rendered in summary mode — no parse attempted', async () => {
    const delta: ChunkArtifact = {
      ...ASSET,
      content: JSON.stringify({ scope: 's', findings: [] }),
    };
    const fixture = TestBed.createComponent(ChunkArtifactBody);
    fixture.componentRef.setInput('artifact', delta);
    fixture.componentRef.setInput('body', 'summary');
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="artifact-delta"]')).toBeNull();
    expect(el.querySelector('[data-testid="artifact-content"]')).toBeNull();
  });

  it('attempts no survey parse either in summary mode', async () => {
    const survey: ChunkArtifact = {
      ...ASSET,
      content: JSON.stringify({ scope: 's', candidates: [] }),
    };
    const fixture = TestBed.createComponent(ChunkArtifactBody);
    fixture.componentRef.setInput('artifact', survey);
    fixture.componentRef.setInput('body', 'summary');
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="artifact-survey"]')).toBeNull();
    expect(el.querySelector('[data-testid="artifact-content"]')).toBeNull();
  });

  it('renders a bounce-envelope as labelled fields with the raw JSON behind the disclosure', async () => {
    const raw = JSON.stringify({
      cause: 'poll-timeout',
      detail: 'no verdict',
      unlanded: [{ repo: 'acme/one', branch: 'feat/x', commit: 'a1', pr: null }],
    });
    const fixture = TestBed.createComponent(ChunkArtifactBody);
    fixture.componentRef.setInput('artifact', { ...ASSET, key: 'bounce-envelope', name: 'bounce-envelope', content: raw });
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="artifact-bounce-cause"]')?.textContent).toContain('poll-timeout');
    expect(el.querySelector('[data-testid="artifact-bounce-detail"]')?.textContent).toContain('no verdict');
    expect(el.querySelector('[data-testid="artifact-bounce-unlanded-0"]')?.textContent).toContain('acme/one');
    el.querySelector<HTMLElement>('[data-testid="artifact-bounce-raw-toggle"] [data-testid="accordion-section-head"]')!.click();
    await fixture.whenStable();
    await fixture.whenStable();
    expect(el.querySelector('[data-testid="artifact-bounce-raw"]')?.textContent).toBe(raw);
  });

  it('renders each unlanded branch as a ref and its pull request as a link', async () => {
    const raw = JSON.stringify({
      cause: 'failure',
      detail: 'two repositories did not land',
      unlanded: [
        { repo: 'acme/one', branch: 'feat/x', commit: 'a1', pr: { number: 7, url: 'https://forge.example/acme/one/pull/7' } },
        { repo: 'acme/two', branch: 'feat/y', commit: 'b2', pr: null },
      ],
    });
    const fixture = TestBed.createComponent(ChunkArtifactBody);
    fixture.componentRef.setInput('artifact', { ...ASSET, key: 'bounce-envelope', name: 'bounce-envelope', content: raw });
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    const withPr = el.querySelector('[data-testid="artifact-bounce-unlanded-0"]')!;
    expect(withPr.textContent).toBe('acme/one @ feat/x, PR #7');
    expect(withPr.querySelector('span[fleetKitRef]')?.textContent).toBe('feat/x');
    const pr = withPr.querySelector<HTMLAnchorElement>('a[fleetKitLink]');
    expect(pr?.textContent).toBe('PR #7');
    expect(pr?.getAttribute('href')).toBe('https://forge.example/acme/one/pull/7');

    const withoutPr = el.querySelector('[data-testid="artifact-bounce-unlanded-1"]')!;
    expect(withoutPr.textContent).toBe('acme/two @ feat/y');
    expect(withoutPr.querySelector('span[fleetKitRef]')?.textContent).toBe('feat/y');
    expect(withoutPr.querySelector('a')).toBeNull();
  });

  it.each([
    ['a genuine diagnostic', 'hub node timed out', 'hub node timed out'],
    ['a known-none', null, 'none'],
  ])('renders %s as a Diagnostic row in place of Detail', async (_name, diagnostic, shown) => {
    const raw = JSON.stringify({ cause: 'failure', detail: diagnostic ?? '', unlanded: [], action: null, diagnostic });
    const fixture = TestBed.createComponent(ChunkArtifactBody);
    fixture.componentRef.setInput('artifact', { ...ASSET, key: 'bounce-envelope', name: 'bounce-envelope', content: raw });
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="artifact-bounce-diagnostic"]')?.textContent).toContain(shown);
    expect(el.querySelector('[data-testid="artifact-bounce-detail"]')).toBeNull();
  });

  it('renders the action a pass answered on an action envelope', async () => {
    const raw = JSON.stringify({
      cause: 'failure',
      detail: 'acme/one did not land: `land` answered failure',
      unlanded: [{ repo: 'acme/one', branch: 'feat/x', commit: 'a1', pr: null }],
      action: { name: 'land', choice: 'failure', log_artifact: 'hub-log.land' },
    });
    const fixture = TestBed.createComponent(ChunkArtifactBody);
    fixture.componentRef.setInput('artifact', { ...ASSET, key: 'bounce-envelope', name: 'bounce-envelope', content: raw });
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="artifact-bounce-action"]')?.textContent).toContain('land answered failure');
    expect(el.querySelector('[data-testid="artifact-bounce-unlanded-0"]')?.textContent).toContain('acme/one');
  });

  it('renders an envelope stored with a step by its detail, with no Step or Output row', async () => {
    const raw = JSON.stringify({
      cause: 'failure',
      detail: 'acme/one did not land: `tests` exited 2',
      unlanded: [],
      step: { name: 'tests', exit_code: 2, output_tail: '2 failed, 40 passed', log_artifact: 'hub-log.tests' },
    });
    expect(parseBounceEnvelope(raw)).not.toBeNull();
    const fixture = TestBed.createComponent(ChunkArtifactBody);
    fixture.componentRef.setInput('artifact', { ...ASSET, key: 'bounce-envelope', name: 'bounce-envelope', content: raw });
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="artifact-bounce-detail"]')?.textContent).toContain('acme/one did not land: `tests` exited 2');
    expect(el.querySelector('[data-testid="artifact-bounce-step"]')).toBeNull();
    expect(el.querySelector('[data-testid="artifact-bounce-output"]')).toBeNull();
    expect(el.querySelector('[data-testid="artifact-bounce-facts"]')?.textContent).not.toContain('2 failed');
  });

  it('renders a bounce-envelope that does not validate verbatim', async () => {
    const raw = '{"cause":"poll-timeout","detail":"no verdict","action":{"name":"land"}}';
    const fixture = TestBed.createComponent(ChunkArtifactBody);
    fixture.componentRef.setInput('artifact', { ...ASSET, key: 'bounce-envelope', name: 'bounce-envelope', content: raw });
    await fixture.whenStable();
    expect(fixture.nativeElement.querySelector('[data-testid="artifact-content"]')?.textContent).toBe(raw);
  });

  it('renders an unparseable bounce-envelope verbatim', async () => {
    const fixture = TestBed.createComponent(ChunkArtifactBody);
    fixture.componentRef.setInput('artifact', { ...ASSET, key: 'bounce-envelope', name: 'bounce-envelope', content: 'not json {' });
    await fixture.whenStable();
    expect(fixture.nativeElement.querySelector('[data-testid="artifact-content"]')?.textContent).toBe('not json {');
  });

  it.each([
    ['surveyChunkArtifact', surveyChunkArtifact(), 'artifact-survey'],
    ['deltaChunkArtifact', deltaChunkArtifact(), 'artifact-delta'],
    ['bounceChunkArtifact', bounceChunkArtifact(), 'artifact-bounce-facts'],
  ])('reaches its structured view from %s defaults', async (_name, artifact, handle) => {
    const fixture = TestBed.createComponent(ChunkArtifactBody);
    fixture.componentRef.setInput('artifact', artifact);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector(`[data-testid="${handle}"]`)).not.toBeNull();
    expect(el.querySelector('[data-testid="artifact-content"]')).toBeNull();
  });
});
