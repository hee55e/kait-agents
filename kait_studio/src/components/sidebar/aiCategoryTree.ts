import {
  INTELLIGENCE_CATEGORY,
  formatIntelligenceCategoryLabel,
  parseIntelligenceCategoryPath,
  resolveIntelligenceCategoryPathOrUncategorized,
} from '../../api/intelligenceTaxonomy.contract'

export interface AICategoryTreeItem {
  ai_instance_id: string
  category?: string | null
  intelligence_category?: string | null
  profile?: {
    category?: string | null
  } | null
  [key: string]: unknown
}

export interface AICategoryTreeNode<T extends AICategoryTreeItem = AICategoryTreeItem> {
  path: string
  label: string
  depth: number
  count: number
  items: T[]
  children: AICategoryTreeNode<T>[]
}

interface MutableAICategoryTreeNode<T extends AICategoryTreeItem> {
  path: string
  label: string
  depth: number
  count: number
  items: T[]
  children: Map<string, MutableAICategoryTreeNode<T>>
}

export interface AICategoryTreeResult<T extends AICategoryTreeItem = AICategoryTreeItem> {
  roots: AICategoryTreeNode<T>[]
  uncategorized: T[]
}

const SEMANTIC_SIBLING_PRIORITY: Record<string, string[]> = {
  '': ['ai_os'],
  'ai_os': ['hq', 'media', 'red_team'],
  'ai_os.hq': ['aria'],
  'ai_os.hq.aria': ['architect', 'assurance', 'execution', 'operations', 'research', 'orchestrator'],
  'ai_os.hq.aria.architect': ['structure', 'design'],
  'ai_os.hq.aria.assurance': ['system', 'tool'],
  'ai_os.hq.aria.operations': ['runtime', 'repo'],
  'ai_os.hq.aria.research': ['reference', 'standards', 'opensource'],
}

function splitCategoryPath(path: string): string[] {
  return path === INTELLIGENCE_CATEGORY.UNCATEGORIZED ? [] : parseIntelligenceCategoryPath(path)
}

function getParentCategoryPath(path: string): string {
  const parts = splitCategoryPath(path)
  if (parts.length <= 1) return ''
  return parts.slice(0, -1).join('.')
}

function getCategoryToken(path: string): string {
  const parts = splitCategoryPath(path)
  return parts[parts.length - 1] || ''
}

function getSemanticSiblingRank(path: string): number {
  const parentPath = getParentCategoryPath(path)
  const token = getCategoryToken(path)
  const order = SEMANTIC_SIBLING_PRIORITY[parentPath]
  if (!order) return Number.MAX_SAFE_INTEGER
  const index = order.indexOf(token)
  return index === -1 ? Number.MAX_SAFE_INTEGER : index
}

function compareAICategoryPath(left: string, right: string): number {
  if (left === right) return 0
  if (left === INTELLIGENCE_CATEGORY.UNCATEGORIZED) return 1
  if (right === INTELLIGENCE_CATEGORY.UNCATEGORIZED) return -1

  const leftParent = getParentCategoryPath(left)
  const rightParent = getParentCategoryPath(right)
  if (leftParent === rightParent) {
    const leftRank = getSemanticSiblingRank(left)
    const rightRank = getSemanticSiblingRank(right)
    if (leftRank !== rightRank) return leftRank - rightRank
  }

  const leftDepth = splitCategoryPath(left).length
  const rightDepth = splitCategoryPath(right).length
  if (leftDepth !== rightDepth) return leftDepth - rightDepth

  return left.localeCompare(right)
}

function toImmutableTree<T extends AICategoryTreeItem>(
  nodes: Map<string, MutableAICategoryTreeNode<T>>
): AICategoryTreeNode<T>[] {
  return Array.from(nodes.values())
    .sort((left, right) => compareAICategoryPath(left.path, right.path))
    .map((node) => ({
      path: node.path,
      label: node.label,
      depth: node.depth,
      count: node.count,
      items: node.items,
      children: toImmutableTree(node.children),
    }))
}

export function buildAICategoryTree<T extends AICategoryTreeItem>(items: T[]): AICategoryTreeResult<T> {
  const roots = new Map<string, MutableAICategoryTreeNode<T>>()
  const uncategorized: T[] = []

  for (const item of items) {
    const normalizedCategory = resolveIntelligenceCategoryPathOrUncategorized(item)
    if (normalizedCategory === INTELLIGENCE_CATEGORY.UNCATEGORIZED) {
      uncategorized.push(item)
      continue
    }

    const parts = parseIntelligenceCategoryPath(normalizedCategory)
    if (parts.length === 0) {
      uncategorized.push(item)
      continue
    }

    let current = roots
    let path = ''

    for (let depth = 0; depth < parts.length; depth += 1) {
      const token = parts[depth]
      path = path ? `${path}.${token}` : token

      let node = current.get(token)
      if (!node) {
        node = {
          path,
          label: formatIntelligenceCategoryLabel(token),
          depth,
          count: 0,
          items: [],
          children: new Map(),
        }
        current.set(token, node)
      }

      node.count += 1
      if (depth === parts.length - 1) {
        node.items.push(item)
      }
      current = node.children
    }
  }

  return {
    roots: toImmutableTree(roots),
    uncategorized,
  }
}
