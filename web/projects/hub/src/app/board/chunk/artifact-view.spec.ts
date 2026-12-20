import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import type { ChunkArtifact } from 'fleet/chunk-detail';
import { ArtifactView } from './artifact-view';

const clean = { text: '', truncated: false };
const row = {
  repository_id: '1', repository_name: 'Library', repository_slug: 'lib-a', slug: 'lint',
  passed: true, timed_out: false, exit_code: 0, stdout: clean, stderr: clean,
};

async function render(content: string, name = 'check-report') {
  TestBed.configureTestingModule({ imports: [ArtifactView], providers: [provideRouter([])] });
  const fixture = TestBed.createComponent(ArtifactView);
  fixture.componentRef.setInput('chunkId', 'chunk');
  fixture.componentRef.setInput('state', 'ready');
  fixture.componentRef.setInput('artifact', {
    name, key: `verify.${name}.4`, node_name: 'verify', node_id: 'node', epoch: 4, kind: 'asset', content,
    recorded_at: null, produced_at: null, branch_name: null, branch_url: null, repo: null, commit_hash: null,
  } satisfies ChunkArtifact);
  await fixture.whenStable();
  return fixture.nativeElement as HTMLElement;
}

describe('ArtifactView', () => {
  it('shows the command that reads the chunk only when it is handed one', async () => {
    const el = await render('text');
    expect(el.querySelector('[data-testid="mobile-artifact-error-cli"]')).toBeNull();

    TestBed.resetTestingModule();
    TestBed.configureTestingModule({ imports: [ArtifactView], providers: [provideRouter([])] });
    const failed = TestBed.createComponent(ArtifactView);
    failed.componentRef.setInput('state', 'error');
    failed.componentRef.setInput('inspectHints', [{ label: 'Read it', command: 'winter hub chunk get ch_1', runnable: true, needs: [] }]);
    await failed.whenStable();
    const shown = (failed.nativeElement as HTMLElement).querySelector('[data-testid="mobile-artifact-error-cli"] code');
    expect(shown?.textContent).toBe('winter hub chunk get ch_1');
  });

  it('shows an empty successful visit', async () => {
    const el = await render(JSON.stringify({ version: 1, summary: 'No checks run', outcome: 'pass', results: [] }));
    expect(el.textContent?.replace(/[\s\u2060]+/g, ' ')).toContain('verify · visit 4 · pass · No checks run');
    expect(el.querySelector('details')).toBeNull();
  });

  it('distinguishes targets and keeps even noisy output literal behind stream disclosures', async () => {
    const noise = '<img src=x onerror=alert(1)>\n'.repeat(200);
    const el = await render(JSON.stringify({
      version: 1, summary: '1/3 checks passed', outcome: 'fail', results: [
        row,
        { ...row, repository_id: '2', repository_slug: 'lib-b', passed: false, exit_code: 7,
          stdout: { text: noise, truncated: true } },
        { ...row, repository_id: null, repository_name: null, repository_slug: null, passed: false,
          timed_out: true, exit_code: null, stderr: { text: '<b>timeout</b>', truncated: false } },
      ],
    }));
    const sections = el.querySelectorAll('section');
    const labels = Array.from(sections, (section) => section.textContent.replace(/[\s\u2060]+/g, ' '));
    expect(labels[0]).toContain('Library:lint (lib-a) · pass · exit 0');
    expect(labels[1]).toContain('Library:lint (lib-b) · fail · exit 7');
    expect(labels[2]).toContain('Workspace / lint · fail · timed out');
    expect(el.querySelector('img, b')).toBeNull();
    const stream = sections[1].querySelector('details')!;
    expect(stream.open).toBe(false);
    expect(stream.querySelector('summary')?.textContent).toBe('stdout (truncated)');
    stream.querySelector('summary')!.click();
    expect(stream.querySelector('pre')?.textContent).toBe(noise);
    expect(sections[2].textContent).toContain('<b>timeout</b>');
  });

  it.each(['check-report', 'notes'])('preserves unrecognized %s content', async (name) => {
    const el = await render('{"version":2,"results":[]}', name);
    expect(el.querySelector('pre')?.textContent).toBe('{"version":2,"results":[]}');
  });
});
