import { projectMarkers, swatchOf } from './project-marker';

const projects = [
  { project_id: 'p1', name: 'Alpha', color: 'blue' },
  { project_id: 'p2', name: 'Beta', color: '#aa00bb' },
];

describe('projectMarkers', () => {
  it('names each project by its colour and name where colours are shown', () => {
    const markerOf = projectMarkers(true, projects);
    expect(markerOf('p1')).toEqual({ color: 'blue', name: 'Alpha' });
    expect(markerOf('p2')).toEqual({ color: '#aa00bb', name: 'Beta' });
  });

  it('marks nothing where colours are not shown', () => {
    expect(projectMarkers(false, projects)('p1')).toBeNull();
  });

  it('marks no unknown or absent project', () => {
    const markerOf = projectMarkers(true, projects);
    expect(markerOf('gone')).toBeNull();
    expect(markerOf(null)).toBeNull();
    expect(projectMarkers(true, undefined)('p1')).toBeNull();
  });
});

describe('swatchOf', () => {
  it("carries a marked project's colour as the option's swatch and its name as the label", () => {
    expect(swatchOf(projectMarkers(true, projects), 'p2')).toEqual({ swatchColor: '#aa00bb', swatchLabel: 'Beta' });
  });

  it('adds no swatch field for an unmarked project', () => {
    expect(swatchOf(projectMarkers(false, projects), 'p2')).toStrictEqual({});
  });
});
