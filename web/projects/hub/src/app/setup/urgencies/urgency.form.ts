import { apply, required, schema, validate } from '@angular/forms/signals';
import { urgencyMarkError, type UrgencyDraft } from './urgency.domain';

export const urgencyEditRules = schema<UrgencyDraft>((p) => {
  required(p.name);
  validate(p.mark, ({ value }) => {
    const message = urgencyMarkError(value());
    return message === null ? null : { kind: 'mark', message };
  });
  validate(p.name, ({ value }) => value() !== '' && !value().trim() ? { kind: 'required', message: 'Required' } : null);
});
export const urgencyCreateRules = schema<UrgencyDraft>((p) => {
  apply(p, urgencyEditRules);
  required(p.slug);
  validate(p.slug, ({ value }) => {
    const slug = value().trim();
    if (slug === '') return value() === '' ? null : { kind: 'required', message: 'Required' };
    return slug.length <= 64 && /^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(slug)
      ? null : { kind: 'slug', message: 'Use 1–64 lowercase letters or digits, separated by single hyphens' };
  });
});
