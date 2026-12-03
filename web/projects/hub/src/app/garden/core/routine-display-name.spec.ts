import { gardenRoutine } from './routine.builders';
import { routineDisplayName } from './routine-display-name';

describe('routineDisplayName', () => {
  const BLIZZARD_NIGHTLY = gardenRoutine({ slug: 'nightly', name: 'Nightly (blizzard)', projectId: 'p_b', projectSlug: 'blizzard' });
  const WINTER_NIGHTLY = gardenRoutine({ slug: 'nightly', name: 'Nightly (winter)', projectId: 'p_w', projectSlug: 'winter' });
  const BOTH = [BLIZZARD_NIGHTLY, WINTER_NIGHTLY];

  it("names each of two projects' same-slug routines by its own project's routine", () => {
    expect(routineDisplayName({ project: 'blizzard', slug: 'nightly' }, BOTH)).toBe('Nightly (blizzard)');
    expect(routineDisplayName({ project: 'winter', slug: 'nightly' }, BOTH)).toBe('Nightly (winter)');
    expect(routineDisplayName({ project: 'winter', slug: 'nightly' }, [...BOTH].reverse())).toBe('Nightly (winter)');
  });

  it("falls back to the slug, never another project's name, when the routine's own project's is not loaded", () => {
    expect(routineDisplayName({ project: 'winter', slug: 'nightly' }, [BLIZZARD_NIGHTLY])).toBe('nightly');
    expect(routineDisplayName({ project: 'acme', slug: 'nightly' }, BOTH)).toBe('nightly');
  });

  it('matches a routine the hub names by project id alone through that id', () => {
    const byId = gardenRoutine({ slug: 'nightly', name: 'Nightly (by id)', projectId: 'p_x', projectSlug: null });
    expect(routineDisplayName({ project: 'p_x', slug: 'nightly' }, [BLIZZARD_NIGHTLY, byId])).toBe('Nightly (by id)');
  });

  it('reads the slug while the routines are not loaded', () => {
    expect(routineDisplayName({ project: 'winter', slug: 'nightly' }, undefined)).toBe('nightly');
  });
});
