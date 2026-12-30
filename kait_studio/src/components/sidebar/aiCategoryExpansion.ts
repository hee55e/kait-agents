export interface AICategoryExpansionNode {
  path: string
  depth: number
}

export type AICategoryExpansionState = Record<string, boolean>

export function resolveAICategoryExpanded(
  state: AICategoryExpansionState,
  node: AICategoryExpansionNode,
): boolean {
  return state[node.path] ?? node.depth === 0
}

export function toggleAICategoryExpansion(
  state: AICategoryExpansionState,
  node: AICategoryExpansionNode,
): AICategoryExpansionState {
  return {
    ...state,
    [node.path]: !resolveAICategoryExpanded(state, node),
  }
}
