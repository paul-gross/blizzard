import type { Listbox } from '@angular/aria/listbox';

/**
 * Whether `list` is in a type-ahead search, where a space belongs to the search rather than picking the active option.
 * Aria exposes no public read of it, so this reaches its private `_pattern`.
 */
export function isTypingAhead<V>(list: Listbox<V>): boolean {
  return list._pattern.listBehavior.isTyping();
}
