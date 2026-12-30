import {
  INTELLIGENCE_CATEGORY,
  parseIntelligenceCategoryPath,
  resolveIntelligenceCategoryPathOrUncategorized,
} from '../../../api/intelligenceTaxonomy.contract'

/**
 * Chat Mini category taxonomy — the single owner of how an AI instance's raw
 * `category` namespace becomes a chat-facing group.
 *
 * The picker is not an architecture browser. A namespace such as
 * `ai_os.hq.kait.architecture.actor` is meaningful to the graph, but as a chip
 * it produced 25 chips of humanized tokens ("External Teams", "Subculture",
 * "Workforce") and one 39-member "Architecture" bucket whose subcategories were
 * all single-member. That reads as "not real categories" because it is: the
 * namespaces are internal, the grouping is not.
 *
 * So the mapping is curated here, in one table, and unknown namespaces fall back
 * to 미분류 instead of leaking a raw token into the rail. Adding a new product
 * area means adding one row to CHAT_MINI_FAMILIES.
 */

export type ChatMiniFamilyId =
  | 'headquarters'
  | 'games'
  | 'creative'
  | 'characters'
  | 'models'
  | 'projects'
  | 'tools'
  | 'validation'
  | 'uncategorized'

export interface ChatMiniFamilyDefinition {
  id: ChatMiniFamilyId
  /** i18n key; the label is never derived from the namespace token. */
  labelKey: string
  order: number
  /** Root namespace tokens that belong to this family. */
  tokens: readonly string[]
  /**
   * Whether this family is large and heterogeneous enough that a second row of
   * subcategory chips helps. Families of single-member subgroups stay flat —
   * a chip that filters to one AI is noise, not navigation.
   */
  grouped: boolean
  /** Prefix tokens that carry no grouping meaning and are stripped before the group token. */
  groupPrefix?: readonly string[]
}

export const CHAT_MINI_FAMILIES: readonly ChatMiniFamilyDefinition[] = [
  {
    id: 'headquarters',
    labelKey: 'chatMini.aiControlSheet.taxonomy.families.headquarters',
    order: 0,
    tokens: ['ai_os'],
    grouped: false,
    groupPrefix: ['ai_os', 'hq', 'kait'],
  },
  {
    id: 'games',
    labelKey: 'chatMini.aiControlSheet.taxonomy.families.games',
    order: 1,
    tokens: ['game', 'games', 'minecraft', 'aegisfront'],
    grouped: true,
  },
  {
    id: 'creative',
    labelKey: 'chatMini.aiControlSheet.taxonomy.families.creative',
    order: 2,
    tokens: ['class', 'design', 'media', 'clothes', 'studio'],
    grouped: false,
  },
  {
    id: 'characters',
    labelKey: 'chatMini.aiControlSheet.taxonomy.families.characters',
    order: 3,
    tokens: ['subculture', 'soop', 'vr'],
    grouped: false,
  },
  {
    id: 'models',
    labelKey: 'chatMini.aiControlSheet.taxonomy.families.models',
    order: 4,
    tokens: ['provider', 'gemini', 'home'],
    grouped: false,
  },
  {
    id: 'projects',
    labelKey: 'chatMini.aiControlSheet.taxonomy.families.projects',
    order: 5,
    tokens: ['place', 'workforce', 'external_teams'],
    grouped: false,
  },
  {
    id: 'tools',
    labelKey: 'chatMini.aiControlSheet.taxonomy.families.tools',
    order: 6,
    tokens: ['execution', 'self'],
    grouped: false,
  },
  {
    id: 'validation',
    labelKey: 'chatMini.aiControlSheet.taxonomy.families.validation',
    order: 7,
    tokens: ['test'],
    grouped: true,
    groupPrefix: ['ai_os', 'validation'],
  },
  {
    id: 'uncategorized',
    labelKey: 'chatMini.aiControlSheet.taxonomy.families.uncategorized',
    order: 8,
    tokens: [],
    grouped: false,
  },
]

const FAMILY_BY_ID = new Map<ChatMiniFamilyId, ChatMiniFamilyDefinition>(
  CHAT_MINI_FAMILIES.map((family) => [family.id, family])
)

/**
 * Subcategory labels worth naming in Korean. Anything absent is humanized from
 * its token, which is acceptable for a short technical group name but not for a
 * product-area name.
 */
const GROUP_LABEL_KEYS: Record<string, string> = {
  'games.production': 'chatMini.aiControlSheet.taxonomy.groups.production',
  'games.engine': 'chatMini.aiControlSheet.taxonomy.groups.engine',
  'games.studio': 'chatMini.aiControlSheet.taxonomy.groups.studio',
  'validation.cleanroom': 'chatMini.aiControlSheet.taxonomy.groups.cleanroom',
  'validation.task_eval': 'chatMini.aiControlSheet.taxonomy.groups.taskEval',
  'validation.test': 'chatMini.aiControlSheet.taxonomy.groups.tests',
}

export interface ChatMiniCategoryResolution {
  /** Normalized full category path. */
  categoryPath: string
  familyId: ChatMiniFamilyId
  familyLabelKey: string
  familyOrder: number
  /** Subcategory id inside the family, or null when the family is flat. */
  groupId: string | null
  groupLabelKey: string | null
  groupLabelFallback: string | null
}

export function humanizeChatMiniToken(token: string): string {
  return token
    .split(/[-_]+/)
    .filter(Boolean)
    .map((part) => {
      if (/^[a-z0-9]+$/.test(part) && part.length <= 3) return part.toUpperCase()
      return part.charAt(0).toUpperCase() + part.slice(1)
    })
    .join(' ')
}

function resolveFamily(tokens: readonly string[]): ChatMiniFamilyDefinition {
  const uncategorized = FAMILY_BY_ID.get('uncategorized') as ChatMiniFamilyDefinition
  if (tokens.length === 0) return uncategorized

  const head = tokens[0]
  if (head === 'ai_os') {
    // `ai_os.validation.*` is its own product area; everything else under ai_os
    // is the headquarters team.
    if (tokens[1] === 'validation') return FAMILY_BY_ID.get('validation') as ChatMiniFamilyDefinition
    return FAMILY_BY_ID.get('headquarters') as ChatMiniFamilyDefinition
  }

  for (const family of CHAT_MINI_FAMILIES) {
    if (family.tokens.includes(head)) return family
  }

  // Unknown namespace: stay honest rather than inventing a chip from a token.
  return uncategorized
}

function resolveGroupToken(
  family: ChatMiniFamilyDefinition,
  tokens: readonly string[]
): string | null {
  if (!family.grouped) return null

  const prefix = family.groupPrefix
  let rest = tokens as readonly string[]
  if (prefix && prefix.length > 0) {
    let matched = 0
    while (matched < prefix.length && rest[matched] === prefix[matched]) matched += 1
    rest = rest.slice(matched)
  } else {
    rest = rest.slice(1)
  }

  return rest[0] ?? null
}

export function resolveChatMiniCategory(category: unknown): ChatMiniCategoryResolution {
  const categoryPath = resolveIntelligenceCategoryPathOrUncategorized(category)
  const tokens = categoryPath === INTELLIGENCE_CATEGORY.UNCATEGORIZED
    ? []
    : parseIntelligenceCategoryPath(categoryPath)
  const family = resolveFamily(tokens)
  const groupToken = resolveGroupToken(family, tokens)
  const groupId = groupToken ? `${family.id}.${groupToken}` : null

  return {
    categoryPath,
    familyId: family.id,
    familyLabelKey: family.labelKey,
    familyOrder: family.order,
    groupId,
    groupLabelKey: groupId ? (GROUP_LABEL_KEYS[groupId] ?? null) : null,
    groupLabelFallback: groupToken ? humanizeChatMiniToken(groupToken) : null,
  }
}

export function isChatMiniFamilyGrouped(familyId: string): boolean {
  return FAMILY_BY_ID.get(familyId as ChatMiniFamilyId)?.grouped === true
}

export function compareChatMiniFamilies(leftId: string, rightId: string): number {
  const left = FAMILY_BY_ID.get(leftId as ChatMiniFamilyId)
  const right = FAMILY_BY_ID.get(rightId as ChatMiniFamilyId)
  const leftOrder = left?.order ?? Number.MAX_SAFE_INTEGER
  const rightOrder = right?.order ?? Number.MAX_SAFE_INTEGER
  if (leftOrder !== rightOrder) return leftOrder - rightOrder
  return leftId.localeCompare(rightId, undefined, { sensitivity: 'base' })
}

/**
 * "Aria 🎵 (Orchestrator)" carries its role in the trailing parenthetical. That
 * is the most useful second line in a picker row, and it is already written by
 * the person who named the AI — no category derivation competes with it.
 */
export function splitChatMiniAIName(name: string): { name: string; role: string | null } {
  const match = name.match(/^(.*?)\s*\(([^()]*)\)\s*$/)
  if (match && match[1].trim()) {
    return { name: match[1].trim(), role: match[2].trim() || null }
  }
  return { name: name.trim(), role: null }
}
