import { useMemo } from 'react'
import clsx from 'clsx'
import { useTranslation, type UseTranslationReturn } from '../../../locales'

type ExpressionFamily = 'input' | 'user_input' | 'await' | 'step' | 'node' | 'unknown'

interface ParsedTextSegment {
  kind: 'text'
  value: string
}

interface ParsedExpressionSegment {
  kind: 'expression'
  raw: string
  display: string
  family: ExpressionFamily
  hint: string
  nodeId?: string
  nodeType?: string
}

type ParsedSegment = ParsedTextSegment | ParsedExpressionSegment
type TranslateFn = UseTranslationReturn['t']

interface ExpressionRendererProps {
  template?: string | null
  nodeLabelMap?: Record<string, string>
  nodeTypeMap?: Record<string, string | undefined>
  awaitLabelMap?: Record<string, string>
  className?: string
  emptyText?: string
}

const EXPRESSION_TOKEN_PATTERN = /\$\{[^}]+\}|\{\{[^}]+\}\}/g
const MULTIMODAL_SUFFIX = ':multimodal'

const BASE_BADGE_CLASS = 'expression-token-badge'

const FAMILY_COLOR_CLASS: Record<ExpressionFamily, string> = {
  input: 'expression-token-badge--input',
  user_input: 'expression-token-badge--user',
  await: 'expression-token-badge--await',
  step: 'expression-token-badge--step',
  node: 'expression-token-badge--node',
  unknown: 'expression-token-badge--unknown',
}

const normalizeNodeType = (nodeType?: string | null): string => {
  if (!nodeType) return ''
  return String(nodeType).toLowerCase().replace(/-/g, '_')
}

const getNodeTypeColorClass = (nodeType?: string): string => {
  const normalized = normalizeNodeType(nodeType)
  if (!normalized) return FAMILY_COLOR_CLASS.node
  if (normalized.includes('llm')) return 'expression-token-badge--input'
  if (normalized.includes('tool')) return 'expression-token-badge--tool'
  if (normalized.includes('script')) return 'expression-token-badge--script'
  if (normalized.includes('merge')) return 'expression-token-badge--merge'
  if (normalized.includes('input')) return 'expression-token-badge--user'
  if (normalized.includes('output')) return 'expression-token-badge--io'
  if (normalized.includes('api')) return 'expression-token-badge--api'
  if (normalized.includes('hitl')) return 'expression-token-badge--await'
  if (normalized.includes('subgraph')) return 'expression-token-badge--input'
  return FAMILY_COLOR_CLASS.node
}

const unwrapExpression = (token: string): string => {
  if (token.startsWith('${') && token.endsWith('}')) return token.slice(2, -1).trim()
  if (token.startsWith('{{') && token.endsWith('}}')) return token.slice(2, -2).trim()
  return token.trim()
}

const parseExpressionToken = (
  rawToken: string,
  nodeLabelMap: Record<string, string>,
  nodeTypeMap: Record<string, string | undefined>,
  awaitLabelMap: Record<string, string>,
  t: TranslateFn
): ParsedExpressionSegment => {
  const rawInner = unwrapExpression(rawToken)
  const hasMultimodal = rawInner.endsWith(MULTIMODAL_SUFFIX)
  const coreInner = hasMultimodal ? rawInner.slice(0, -MULTIMODAL_SUFFIX.length).trim() : rawInner
  const suffix = hasMultimodal ? MULTIMODAL_SUFFIX : ''

  const normalizedPath = coreInner.startsWith('nodes.') ? coreInner.slice('nodes.'.length) : coreInner
  const parts = normalizedPath.split('.').filter(Boolean)
  const root = parts[0] || ''
  const rest = parts.slice(1)

  if (root === 'input') {
    const display = `input${rest.length ? '.' + rest.join('.') : ''}${suffix}`
    return {
      kind: 'expression',
      raw: rawToken,
      display,
      family: 'input',
      hint: t('graph.expressionRenderer.hints.previousNodeInput'),
    }
  }

  if (root === 'user_input') {
    const display = `user_input${rest.length ? '.' + rest.join('.') : ''}${suffix}`
    return {
      kind: 'expression',
      raw: rawToken,
      display,
      family: 'user_input',
      hint: t('graph.expressionRenderer.hints.initialUserInput'),
    }
  }

  if (root === 'step') {
    const display = `step${rest.length ? '.' + rest.join('.') : ''}${suffix}`
    return {
      kind: 'expression',
      raw: rawToken,
      display,
      family: 'step',
      hint: t('graph.expressionRenderer.hints.currentExecutionStep'),
    }
  }

  if (root === 'await') {
    if (rest.length === 0) {
      return {
        kind: 'expression',
        raw: rawToken,
        display: `await${suffix}`,
        family: 'await',
        hint: t('graph.expressionRenderer.hints.fullAwaitOutput'),
      }
    }
    const awaitNodeId = rest[0]
    const awaitLabel = awaitLabelMap[awaitNodeId] || nodeLabelMap[awaitNodeId] || awaitNodeId
    const fieldPath = rest.slice(1).join('.')
    const display = `await:${awaitLabel}${fieldPath ? '.' + fieldPath : ''}${suffix}`
    return {
      kind: 'expression',
      raw: rawToken,
      display,
      family: 'await',
      hint: t('graph.expressionRenderer.hints.awaitNodeReference', { label: awaitLabel }),
      nodeId: awaitNodeId,
      nodeType: nodeTypeMap[awaitNodeId],
    }
  }

  if (!root) {
    return {
      kind: 'expression',
      raw: rawToken,
      display: rawInner,
      family: 'unknown',
      hint: t('graph.expressionRenderer.hints.unresolvableExpression'),
    }
  }

  const nodeId = root
  const nodeLabel = nodeLabelMap[nodeId] || nodeId
  const fieldPath = rest.join('.')
  const display = `${nodeLabel}${fieldPath ? '.' + fieldPath : ''}${suffix}`
  return {
    kind: 'expression',
    raw: rawToken,
    display,
    family: 'node',
    hint: t('graph.expressionRenderer.hints.nodeReference', {
      label: `${nodeLabel}${nodeLabel === nodeId ? '' : ` / ${nodeId}`}`,
    }),
    nodeId,
    nodeType: nodeTypeMap[nodeId],
  }
}

const parseTemplate = (
  template: string,
  nodeLabelMap: Record<string, string>,
  nodeTypeMap: Record<string, string | undefined>,
  awaitLabelMap: Record<string, string>,
  t: TranslateFn
): ParsedSegment[] => {
  if (!template) return []
  const segments: ParsedSegment[] = []
  let cursor = 0

  for (const match of template.matchAll(EXPRESSION_TOKEN_PATTERN)) {
    const token = match[0]
    const index = match.index ?? 0
    if (index > cursor) {
      segments.push({ kind: 'text', value: template.slice(cursor, index) })
    }
    segments.push(parseExpressionToken(token, nodeLabelMap, nodeTypeMap, awaitLabelMap, t))
    cursor = index + token.length
  }

  if (cursor < template.length) {
    segments.push({ kind: 'text', value: template.slice(cursor) })
  }

  return segments
}

function ExpressionRenderer({
  template,
  nodeLabelMap = {},
  nodeTypeMap = {},
  awaitLabelMap = {},
  className,
  emptyText,
}: ExpressionRendererProps) {
  const { t } = useTranslation()
  const normalizedTemplate = typeof template === 'string' ? template : ''
  const emptyMessage = emptyText ?? t('graph.expressionRenderer.emptyText')

  const segments = useMemo(
    () => parseTemplate(normalizedTemplate, nodeLabelMap, nodeTypeMap, awaitLabelMap, t),
    [normalizedTemplate, nodeLabelMap, nodeTypeMap, awaitLabelMap, t]
  )

  if (!normalizedTemplate.trim()) {
    return (
      <p className={clsx('text-xs leading-relaxed', className)}>
        {emptyMessage}
      </p>
    )
  }

  return (
    <div className={clsx('whitespace-pre-wrap break-words leading-relaxed text-xs font-mono text-ide-text', className)}>
      {segments.map((segment, index) => {
        if (segment.kind === 'text') {
          return (
            <span key={`txt-${index}`} className="">
              {segment.value}
            </span>
          )
        }
        const badgeClass = segment.family === 'node' || (segment.family === 'await' && segment.nodeId)
          ? getNodeTypeColorClass(segment.nodeType)
          : FAMILY_COLOR_CLASS[segment.family]

        return (
          <span
            key={`expr-${index}`}
            className={clsx(BASE_BADGE_CLASS, badgeClass)}
            title={`${segment.hint}\n${t('graph.expressionRenderer.expressionLabel')}: ${segment.raw}`}
          >
            {segment.display}
          </span>
        )
      })}
    </div>
  )
}

export default ExpressionRenderer
