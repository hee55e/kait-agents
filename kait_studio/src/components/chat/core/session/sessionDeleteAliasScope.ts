import { resolveSessionAliasChain } from './sessionAliasResolution'

export interface SessionDeleteAliasScope {
  runtimeKeys: Set<string>
  aliasKeysToDelete: Set<string>
}

export function collectSessionDeleteAliasScope(
  sessionAliases: ReadonlyMap<string, string>,
  normalizedTargetSessionId: string,
  targetSessionKey: string,
): SessionDeleteAliasScope {
  const runtimeKeys = new Set<string>([normalizedTargetSessionId, targetSessionKey])

  for (const aliasKey of sessionAliases.keys()) {
    if (resolveSessionAliasChain(sessionAliases, aliasKey) === targetSessionKey) {
      runtimeKeys.add(aliasKey)
    }
  }

  const aliasKeysToDelete = new Set<string>()
  for (const [aliasKey, aliasTarget] of Array.from(sessionAliases.entries())) {
    const resolvedAliasKey = resolveSessionAliasChain(sessionAliases, aliasKey)
    if (
      aliasKey === normalizedTargetSessionId ||
      aliasTarget === normalizedTargetSessionId ||
      resolvedAliasKey === targetSessionKey
    ) {
      aliasKeysToDelete.add(aliasKey)
    }
  }

  return { runtimeKeys, aliasKeysToDelete }
}
