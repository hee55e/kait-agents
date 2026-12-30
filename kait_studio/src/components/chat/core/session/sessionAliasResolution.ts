export function resolveSessionAliasChain(
  sessionAliases: ReadonlyMap<string, string>,
  sessionKey: string,
): string {
  let current = sessionKey
  const visited = new Set<string>()
  while (sessionAliases.has(current) && !visited.has(current)) {
    visited.add(current)
    current = sessionAliases.get(current) as string
  }
  return current
}
