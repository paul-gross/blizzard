interface Tail {
  text: string;
  truncated: boolean;
}

interface Result {
  repository_id: string | null;
  repository_name: string | null;
  repository_slug: string | null;
  slug: string;
  passed: boolean;
  timed_out: boolean;
  exit_code: number | null;
  stdout: Tail;
  stderr: Tail;
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function tail(value: unknown): value is Tail {
  return record(value) && typeof value['text'] === 'string' && typeof value['truncated'] === 'boolean';
}

function result(value: unknown): value is Result {
  if (!record(value)) return false;
  const { repository_id, repository_name, repository_slug, slug, timed_out, exit_code, passed, stdout, stderr } = value;
  const target = repository_id === null
    ? repository_name === null && repository_slug === null
    : typeof repository_id === 'string' && typeof repository_name === 'string' && typeof repository_slug === 'string';
  return target && typeof slug === 'string' && typeof passed === 'boolean' && typeof timed_out === 'boolean'
    && (timed_out ? exit_code === null : Number.isInteger(exit_code)) && tail(stdout) && tail(stderr);
}

/** A malformed or unfamiliar asset falls through to the verbatim renderer. */
export function parseCheckReport(raw: string) {
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!record(parsed) || parsed['version'] !== 1) return null;
  const { summary, outcome, results } = parsed;
  if (typeof summary !== 'string' || (outcome !== 'pass' && outcome !== 'fail')
    || !Array.isArray(results) || !results.every(result)) return null;

  const byName = new Map<string, Set<string>>();
  for (const row of results) {
    if (row.repository_name === null || row.repository_id === null) continue;
    const ids = byName.get(row.repository_name) ?? new Set<string>();
    byName.set(row.repository_name, ids.add(row.repository_id));
  }
  return {
    summary,
    outcome,
    rows: results.map((row) => ({
      label: row.repository_name === null ? `Workspace / ${row.slug}` : `${row.repository_name}:${row.slug}`,
      qualifier: row.repository_name !== null && (byName.get(row.repository_name)?.size ?? 0) > 1
        ? row.repository_slug : null,
      verdict: row.passed ? 'pass' : 'fail',
      status: row.timed_out ? 'timed out' : `exit ${row.exit_code}`,
      streams: [{ ...row.stdout, name: 'stdout' }, { ...row.stderr, name: 'stderr' }],
    })),
  };
}
