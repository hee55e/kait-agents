// 기능 Disable 단일 선언 레지스트리
// 재Enable는 enabled 값을 true로 변경하면 됩니다.

export const STUDIO_FEATURE_IDS = {
  sidebarAiImport: 'sidebar.ai_import',
  sidebarAiCreatorExperimental: 'sidebar.ai_creator_experimental',
  myToolsMagicPaste: 'my_tools.magic_paste',
  logicNodeScript: 'logic_nodes.script',
  logicNodeHitl: 'logic_nodes.hitl',
  logicNodeApi: 'logic_nodes.api',
  logicNodeSubgraph: 'logic_nodes.subgraph',
} as const

export type StudioFeatureId = typeof STUDIO_FEATURE_IDS[keyof typeof STUDIO_FEATURE_IDS]

export interface StudioFeatureGate {
  enabled: boolean
  label: string
  reasonWhenDisabled: string
}

export const STUDIO_FEATURE_GATES: Record<StudioFeatureId, StudioFeatureGate> = {
  [STUDIO_FEATURE_IDS.sidebarAiImport]: {
    enabled: false,
    label: 'Import AI',
    reasonWhenDisabled: 'AI import is temporarily disabled while schema and compatibility validation is being stabilized.',
  },
  [STUDIO_FEATURE_IDS.sidebarAiCreatorExperimental]: {
    enabled: false,
    label: 'Create AI (Experimental)',
    reasonWhenDisabled: 'Experimental AI creation flow is temporarily disabled while stabilization is in progress.',
  },
  [STUDIO_FEATURE_IDS.myToolsMagicPaste]: {
    enabled: false,
    label: 'Magic Paste',
    reasonWhenDisabled: 'Magic Paste is currently disabled while generation quality and safety are being improved.',
  },
  [STUDIO_FEATURE_IDS.logicNodeScript]: {
    enabled: true,
    label: 'Script Node',
    reasonWhenDisabled: 'Script node is currently disabled while execution stability is being improved.',
  },
  [STUDIO_FEATURE_IDS.logicNodeHitl]: {
    enabled: false,
    label: 'HITL Node',
    reasonWhenDisabled: 'HITL node is currently disabled while approval-flow consistency is being improved.',
  },
  [STUDIO_FEATURE_IDS.logicNodeApi]: {
    enabled: false,
    label: 'API Node',
    reasonWhenDisabled: 'API node is currently disabled while template and validation rules are being refined.',
  },
  [STUDIO_FEATURE_IDS.logicNodeSubgraph]: {
    enabled: false,
    label: 'SubGraph Node',
    reasonWhenDisabled: 'SubGraph node is currently disabled while connection/restore stability is being improved.',
  },
}

export const LOGIC_NODE_FEATURE_MAP: Partial<Record<string, StudioFeatureId>> = {
  script_node: STUDIO_FEATURE_IDS.logicNodeScript,
  hitl_node: STUDIO_FEATURE_IDS.logicNodeHitl,
  api_node: STUDIO_FEATURE_IDS.logicNodeApi,
  subgraph_node: STUDIO_FEATURE_IDS.logicNodeSubgraph,
}

export const TOOL_TEMPLATE_FEATURE_MAP: Partial<Record<string, StudioFeatureId>> = {
  magic_paste: STUDIO_FEATURE_IDS.myToolsMagicPaste,
}

export function getStudioFeatureGate(featureId: StudioFeatureId): StudioFeatureGate {
  return STUDIO_FEATURE_GATES[featureId]
}

export function isStudioFeatureEnabled(featureId: StudioFeatureId): boolean {
  return getStudioFeatureGate(featureId).enabled
}

export function getStudioFeatureDisabledReason(featureId: StudioFeatureId): string | null {
  const gate = getStudioFeatureGate(featureId)
  return gate.enabled ? null : gate.reasonWhenDisabled
}

export function getLogicNodeFeatureId(nodeType: string): StudioFeatureId | null {
  return LOGIC_NODE_FEATURE_MAP[nodeType] ?? null
}

export function isLogicNodeEnabled(nodeType: string): boolean {
  const featureId = getLogicNodeFeatureId(nodeType)
  return featureId ? isStudioFeatureEnabled(featureId) : true
}

export function getLogicNodeDisabledReason(nodeType: string): string | null {
  const featureId = getLogicNodeFeatureId(nodeType)
  if (!featureId) return null
  return getStudioFeatureDisabledReason(featureId)
}

export function getToolTemplateFeatureId(templateId: string): StudioFeatureId | null {
  return TOOL_TEMPLATE_FEATURE_MAP[templateId] ?? null
}

export function isToolTemplateEnabled(templateId: string): boolean {
  const featureId = getToolTemplateFeatureId(templateId)
  return featureId ? isStudioFeatureEnabled(featureId) : true
}

export function getToolTemplateDisabledReason(templateId: string): string | null {
  const featureId = getToolTemplateFeatureId(templateId)
  if (!featureId) return null
  return getStudioFeatureDisabledReason(featureId)
}
