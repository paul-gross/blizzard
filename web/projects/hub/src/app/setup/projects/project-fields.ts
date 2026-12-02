import { PROJECT_COLORS } from '../../core/project-color.translate';
import type { ConfigFieldView } from '../config-field-tree.model';
import type { ProjectDraft } from './project.domain';

export const PROJECT_FIELDS: readonly ConfigFieldView<ProjectDraft>[] = [
  { key: 'slug', label: 'Slug', kind: 'text' },
  { key: 'name', label: 'Name', kind: 'text' },
  { key: 'description', label: 'Description', kind: 'text' },
];

/** An existing project's fields: the create ones plus its color, picked from the palette or a custom `#rrggbb`. */
export const PROJECT_EDIT_FIELDS: readonly ConfigFieldView<ProjectDraft>[] = [
  ...PROJECT_FIELDS,
  { key: 'color', label: 'Color', kind: 'color', options: PROJECT_COLORS.map((value) => ({ value, label: value })) },
];
