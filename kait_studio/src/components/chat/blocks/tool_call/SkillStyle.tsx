import { memo, useMemo, useState, type Dispatch, type SetStateAction } from 'react'
import { BookOpen, CircleDot, Info } from 'lucide-react'
import { useTranslation } from '../../../../locales'
import { InlineProcessRow, InlineProcessSegment } from '../common/InlineProcessSegment'

export interface ToolCallBlock {
  toolName?: string
  status?: string
  completed?: boolean
  arguments?: Record<string, unknown>
  toolArgs?: Record<string, unknown>
  result?: unknown
  [key: string]: unknown
}

export interface SkillStyleProps {
  block: ToolCallBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

interface SkillInvocationReceipt {
  skillName: string | null
  status: string | null
  executionMode: string | null
  sourceKind: string | null
  sourceRef: string | null
  bodyLoaded: boolean | null
  textChars: string | null
  userMessageChars: string | null
  contentChars: string | null
  attachmentsCount: string | null
  sourceTruth: string | null
  fullPayloadDuplicated: boolean | null
}

function toText(value: unknown): string | null {
  if (value === null || value === undefined) return null
  return String(value).trim() || null
}

function toBoolean(value: unknown): boolean | null {
  if (typeof value === 'boolean') return value
  if (typeof value !== 'string') return null
  const normalized = value.trim().toLowerCase()
  if (normalized === 'true') return true
  if (normalized === 'false') return false
  return null
}

function toCountText(value: unknown): string | null {
  if (typeof value === 'number' && Number.isFinite(value)) return String(Math.trunc(value))
  const text = toText(value)
  return text && /^\d+$/.test(text) ? text : null
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function extractSkillInvocationReceipt(payload: Record<string, unknown>, block: ToolCallBlock): SkillInvocationReceipt | null {
  const metadata = isRecord(payload.metadata) ? payload.metadata : null
  const delivery = metadata && isRecord(metadata.input_injection_delivery) ? metadata.input_injection_delivery : null
  const invocation = metadata && isRecord(metadata.skill_invocation) ? metadata.skill_invocation : null
  const toolName = String(block.toolName || '').trim().toLowerCase()
  const skillName =
    toText(payload.skill_name)
    || toText(payload.skillName)
    || (invocation ? toText(invocation.skill_name) || toText(invocation.skillName) : null)

  if (toolName !== 'invoke_skill' && !skillName && !delivery && !invocation) return null

  return {
    skillName,
    status: toText(payload.status) || (invocation ? toText(invocation.status) : null),
    executionMode: toText(payload.execution_mode) || (invocation ? toText(invocation.execution_mode) : null),
    sourceKind: invocation ? toText(invocation.source_kind) : null,
    sourceRef: invocation ? toText(invocation.source_ref) : null,
    bodyLoaded: invocation ? toBoolean(invocation.body_loaded) : null,
    textChars: delivery ? toCountText(delivery.text_chars) : null,
    userMessageChars: delivery ? toCountText(delivery.user_message_chars) : null,
    contentChars: delivery ? toCountText(delivery.content_chars) : null,
    attachmentsCount: delivery ? toCountText(delivery.attachments_count) : null,
    sourceTruth: delivery ? toText(delivery.source_truth) : null,
    fullPayloadDuplicated: delivery ? toBoolean(delivery.full_payload_duplicated_in_tool_result) : null,
  }
}

function parsePayload(result: unknown): Record<string, unknown> {
  if (result && typeof result === 'object' && !Array.isArray(result)) {
    return result as Record<string, unknown>
  }
  if (typeof result === 'string') {
    try {
      const parsed = JSON.parse(result)
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        return parsed as Record<string, unknown>
      }
    } catch {
      // Fallback
    }
  }
  return {}
}

function SkillStyle({ block, expanded: propExpanded, setExpanded: propSetExpanded }: SkillStyleProps) {
  const { t } = useTranslation()
  const [localExpanded, setLocalExpanded] = useState(false)
  const expanded = propExpanded ?? localExpanded
  const setExpanded = propSetExpanded ?? setLocalExpanded

  const payload = useMemo(() => parsePayload(block.result), [block.result])
  const receipt = useMemo(() => extractSkillInvocationReceipt(payload, block), [payload, block])

  if (!receipt) {
    return null
  }

  const skillName = receipt.skillName || 'unknown'
  const isCompleted = block.completed || receipt.status === 'inline_ready' || receipt.status === 'fork_ready'
  const tone = block.status === 'error' ? 'failed' : isCompleted ? 'complete' : 'running'

  // Status text normalization
  const rawStatus = receipt.status
  let statusLabel = 'Completed'
  if (rawStatus === 'inline_ready' || rawStatus === 'fork_ready') {
    statusLabel = 'Ready'
  } else if (rawStatus) {
    statusLabel = rawStatus
      .replace(/[_-]+/g, ' ')
      .trim()
      .replace(/\b\w/g, (char) => char.toUpperCase())
  } else if (tone === 'running') {
    statusLabel = 'Running'
  }

  // Build minimal summary metrics
  const charCount = receipt.contentChars || receipt.textChars || receipt.userMessageChars
  const metrics = [
    receipt.executionMode ? `${receipt.executionMode} mode` : null,
    charCount ? `${Number(charCount).toLocaleString()} chars` : null,
  ].filter(Boolean).join(' · ')

  return (
    <InlineProcessSegment
      icon={BookOpen}
      label={`Skill: ${skillName}`}
      summary={metrics}
      statusLabel={statusLabel}
      expanded={expanded}
      onToggle={() => setExpanded(!expanded)}
      tone={tone}
      ariaLabel={expanded ? `Collapse details for Skill: ${skillName}` : `View detail for Skill: ${skillName}`}
    >
      {receipt.sourceRef && (
        <InlineProcessRow
          icon={CircleDot}
          title={receipt.sourceRef}
          meta="Source Reference"
        />
      )}
      {receipt.sourceTruth && (
        <InlineProcessRow
          icon={CircleDot}
          title={receipt.sourceTruth === 'injected_user_message' ? 'model context only' : receipt.sourceTruth}
          meta="Source Truth"
        />
      )}
      {receipt.fullPayloadDuplicated === false && (
        <InlineProcessRow
          icon={Info}
          title="Full skill instructions were delivered to model context, not duplicated inside this tool result."
          meta="Delivery"
        />
      )}
    </InlineProcessSegment>
  )
}

export default memo(SkillStyle)
