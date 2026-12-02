import { openWord } from 'fleet/core';
import type { HubSettingsChange } from './hub-settings.domain';
import type { ConfigFieldChange } from '../../core/config-history/config-history.domain';
import type { RevisionFieldVm, RevisionRowVm } from '../../core/config-history/config-history.model';
import { formatDiffValue } from '../../core/config-history/config-field-diff.model';
import { fallbackSpec, settingGroup, settingSpec, type SettingSpec } from './hub-settings-catalog.model';
import { defaultText } from './hub-settings-draft.model';

export function changesOf(pages: readonly { changes: readonly HubSettingsChange[] }[] | undefined): HubSettingsChange[] {
  return pages?.flatMap((page) => page.changes) ?? [];
}
/** A setting's value as its field words it (units, choice labels, on/off); the hub's label wins when it sends one. */
function valueText(spec: SettingSpec, label: string | null, value: unknown): string {
  if (label !== null) return label;
  if (value === null || value === undefined) return formatDiffValue(value);
  return defaultText(spec, value) ?? formatDiffValue(value);
}

/** A setting's row label, qualified by its group so same-titled settings in different groups stay distinct. */
function settingLabel(key: string, spec: SettingSpec): string {
  const group = settingGroup(key);
  return group ? `${group.title} · ${spec.title}` : spec.title;
}

function settingFieldOf(change: ConfigFieldChange): RevisionFieldVm {
  const spec = settingSpec(change.field) ?? fallbackSpec(change.field);
  return {
    field: settingLabel(change.field, spec),
    old: valueText(spec, change.old_label, change.old),
    new: valueText(spec, change.new_label, change.new),
  };
}

/** The Revisions list — one row per settings revision, each listing every setting it changed. */
export function revisionsOf(changes: readonly HubSettingsChange[]): readonly RevisionRowVm[] {
  return changes.map((c) => ({
    id: c.id,
    revision: c.revision,
    op: openWord(c.op),
    fields: '',
    at: c.recorded_at,
    actor: c.actor,
    door: openWord(c.door),
    applyId: c.apply_id,
    created: c.op === 'seed' || c.op === 'create',
    changes: c.diff.map(settingFieldOf),
  }));
}
