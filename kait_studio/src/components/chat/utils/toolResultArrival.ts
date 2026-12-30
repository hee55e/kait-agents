export function placeResolvedItemAtArrival<T>(
  items: readonly T[],
  matchedIndex: number,
  resolvedItem: T
): T[] {
  if (matchedIndex < 0) return [...items, resolvedItem]
  if (matchedIndex === items.length - 1) {
    const next = [...items]
    next[matchedIndex] = resolvedItem
    return next
  }
  return [
    ...items.slice(0, matchedIndex),
    ...items.slice(matchedIndex + 1),
    resolvedItem,
  ]
}
