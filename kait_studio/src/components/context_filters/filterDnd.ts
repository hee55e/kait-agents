/**
 * Filter browser drag-and-drop contract.
 *
 * HTML5 DnD exposes only `dataTransfer.types` during dragover (payload is
 * read-blocked until drop), so the filter's output_type is encoded into a
 * type token. Lanes gate droppability by checking for their own part token.
 */

/** Payload type carrying the filter_id (readable on drop only). */
export const FILTER_DND_MIME = 'application/x-kait-filter'

/** Present when the drag started from a dock module (reorder) instead of the library. */
export const FILTER_DND_DOCK_MIME = 'application/x-kait-dock-filter'

/** Part token — membership in dataTransfer.types gates lane droppability during dragover. */
export function filterDndPartMime(outputType: string): string {
  return `application/x-kait-filter-part--${String(outputType || 'other').trim().toLowerCase()}`
}

export function dragCarriesPart(types: readonly string[], outputType: string): boolean {
  return types.includes(filterDndPartMime(outputType))
}

export function dragCarriesFilter(types: readonly string[]): boolean {
  return types.includes(FILTER_DND_MIME)
}

export function dragIsDockReorder(types: readonly string[]): boolean {
  return types.includes(FILTER_DND_DOCK_MIME)
}
