import { memo, useEffect, useMemo, useRef, useState, type Dispatch, type SetStateAction } from 'react'
import {
  AlertCircle,
  Bot,
  Check,
  ChevronDown,
  ChevronRight,
  Loader2,
  Sparkles,
  Wrench,
} from 'lucide-react'
import clsx from 'clsx'
import { shallow } from 'zustand/shallow'
import MarkdownRenderer from '../../../common/MarkdownRenderer'
import useStore from '../../../../stores/useStore'
import {
  ToolCallFamilyCanvas,
  ToolCallFamilySignals,
  buildToolCallFamilyRootClassName,
  buildToolCallFamilySubtlePanelClassName,
  buildToolCallFamilyChipClassName,
} from './toolCallVisualGrammar'
import { useToolCallSegmentChrome } from './segmentChrome'
import { ToolCallSegmentHeader } from './ToolCallSegmentHeader'
import { DisclosureMotion } from '../../../ui/DisclosureMotion'
import { normalizeProfileImageCandidate } from '../../../../utils/profileImageGuard'
import { AIIdentityAvatar } from '../../../ui/AIIdentityAvatar'

interface AIProfilePayload {
  ai_instance_id?: string
  name?: string
  description?: string | null
  purpose?: string | null
  category?: string
  profile_image_url?: string | null
  updated_at?: string | null
  processor_name?: string
  filter_enabled?: boolean
  [key: string]: unknown
}

interface AIProfileResult {
  success?: boolean
  operation?: 'read' | 'update' | string
  changed?: boolean
  changed_fields?: string[]
  profile?: AIProfilePayload
  error?: string
  error_code?: string
  message?: string
  [key: string]: unknown
}

function extractBalancedJsonAfter(text: string, marker: string): unknown | null {
  const markerIndex = text.toLowerCase().indexOf(marker.toLowerCase())
  if (markerIndex < 0) return null

  const start = text.indexOf('{', markerIndex + marker.length)
  if (start < 0) return null

  let depth = 0
  let inString = false
  let escaped = false
  for (let index = start; index < text.length; index += 1) {
    const char = text[index]
    if (inString) {
      if (escaped) {
        escaped = false
      } else if (char === '\\') {
        escaped = true
      } else if (char === '"') {
        inString = false
      }
      continue
    }

    if (char === '"') {
      inString = true
      continue
    }
    if (char === '{') depth += 1
    if (char === '}') {
      depth -= 1
      if (depth === 0) {
        try {
          return JSON.parse(text.slice(start, index + 1)) as unknown
        } catch {
          return null
        }
      }
    }
  }
  return null
}

function extractChangedFields(text: string): string[] {
  const match = text.match(/changed[_ ]fields\s*:\s*(\[[^\n\r]*\])/i)
  if (!match) return []
  try {
    const parsed = JSON.parse(match[1]) as unknown
    return Array.isArray(parsed)
      ? parsed.filter((entry): entry is string => typeof entry === 'string' && entry.trim().length > 0)
      : []
  } catch {
    return []
  }
}

function parseProjectionText(text: string): AIProfileResult | null {
  if (!/\bai_profile\b/i.test(text)) return null

  const operationMatch = text.match(/\bai_profile\.(read|update)\b/i) || text.match(/(?:^|\n)\s*operation\s*:\s*(read|update)\b/i)
  const operation = operationMatch?.[1]?.toLowerCase() as 'read' | 'update' | undefined
  const changedMatch = text.match(/(?:^|\n|\s)changed\s*:\s*(true|false)\b/i)
  const profileCandidate = extractBalancedJsonAfter(text, 'profile:')
  const profile = typeof profileCandidate === 'object' && profileCandidate !== null && !Array.isArray(profileCandidate)
    ? profileCandidate as AIProfilePayload
    : undefined
  const changedFields = extractChangedFields(text)
  const isError = /^\s*(ERR|ERROR|FAIL|FAILED)\b/i.test(text)

  if (!operation && changedMatch === null && !profile && !isError) return null

  return {
    success: !isError,
    operation: operation || (changedMatch ? 'update' : 'read'),
    changed: changedMatch ? changedMatch[1].toLowerCase() === 'true' : undefined,
    changed_fields: changedFields.length > 0 ? changedFields : undefined,
    profile,
    message: profile ? undefined : text.replace(/\s+/g, ' ').trim(),
    error: isError ? text.split(/\r?\n/, 1)[0] : undefined,
  }
}

interface AIProfileBlock {
  toolName?: string
  status?: 'running' | 'completed' | 'error' | string
  completed?: boolean
  hideToolCall?: boolean
  arguments?: Record<string, unknown>
  result?: unknown
  [key: string]: unknown
}

interface AIProfileStyleProps {
  block: AIProfileBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

function parseResult(raw: unknown): AIProfileResult {
  if (!raw) return {}
  if (typeof raw === 'object') return raw as AIProfileResult
  if (typeof raw !== 'string') return { message: String(raw) }

  const text = raw.trim()
  if (!text) return {}
  try {
    return JSON.parse(text) as AIProfileResult
  } catch {
    const projection = parseProjectionText(text)
    return projection || { message: text }
  }
}

function toDisplayTime(iso?: string | null): string {
  if (!iso) return '-'
  try {
    const dt = new Date(iso)
    if (Number.isNaN(dt.getTime())) return iso
    return dt.toLocaleString()
  } catch {
    return iso
  }
}

function hasStructuredProfilePayload(result: AIProfileResult): boolean {
  return Boolean(
    (result.profile && Object.keys(result.profile).length > 0) ||
    result.changed !== undefined ||
    result.changed_fields !== undefined
  )
}

function buildDetailMarkdown(result: AIProfileResult): string {
  if (result.error) {
    return [
      '### Profile Update Failed',
      `- Code: \`${result.error_code || 'unknown_error'}\``,
      `- Message: ${result.error}`,
    ].join('\n')
  }

  if (result.message && !hasStructuredProfilePayload(result)) {
    return ['### AI Profile Tool Result', '', result.message].join('\n')
  }

  const profile = result.profile || {}
  const operation = result.operation || 'read'
  const changedFields = Array.isArray(result.changed_fields) ? result.changed_fields : []
  const changed = Boolean(result.changed)
  const desc =
    typeof profile.description === 'string' && profile.description.trim()
      ? profile.description.trim()
      : '_No description_'
  const purpose =
    typeof profile.purpose === 'string' && profile.purpose.trim()
      ? profile.purpose.trim()
      : '_No purpose_'

  const lines = [
    `### ${operation === 'update' ? 'Self Profile Updated' : 'Self Profile Snapshot'}`,
    `- Name: \`${profile.name || '(unnamed)'}\``,
    `- Category: \`${profile.category || '_uncategorized'}\``,
    `- Processor: \`${profile.processor_name || '-'}\``,
    `- ai_profile Filter: \`${profile.filter_enabled === false ? 'disabled' : 'enabled'}\``,
    `- Updated At: \`${toDisplayTime(profile.updated_at)}\``,
  ]

  if (operation === 'update') {
    lines.push(`- Changed: \`${changed ? 'yes' : 'no'}\``)
    lines.push(`- Changed Fields: \`${changedFields.join(', ') || '-'}\``)
  }

  lines.push('', '### Purpose', '', purpose)
  lines.push('', '### Description', '', desc)
  return lines.join('\n')
}

function summaryText(result: AIProfileResult, operation: string): string {
  if (result.error) return result.error
  if (result.message && !hasStructuredProfilePayload(result)) {
    return result.message.replace(/\s+/g, ' ').trim()
  }
  const profile = result.profile || {}
  const name = profile.name || 'Unnamed AI'
  if (operation === 'update') {
    if (result.changed) {
      const fields = Array.isArray(result.changed_fields) ? result.changed_fields : []
      return `${name} · ${fields.length ? fields.join(', ') : 'profile'} updated`
    }
    return `${name} · no profile change`
  }
  return `${name} · profile snapshot loaded`
}

const AI_PROFILE_UPDATE_ARGUMENT_KEYS = new Set([
  'name',
  'description',
  'purpose',
  'category',
  'profile_image_url',
  'profileImageUrl',
  'patches',
])

function normalizeOperationToken(value: unknown): string {
  return typeof value === 'string' ? value.trim().toLowerCase() : ''
}

function inferOperationFromArguments(args?: Record<string, unknown>): 'read' | 'update' {
  if (!args) return 'read'

  const operation = normalizeOperationToken(args.operation)
  if (operation === 'update') return 'update'
  if (operation === 'read') return 'read'

  const action = normalizeOperationToken(args.action)
  if (action === 'update' || action === 'update_profile') return 'update'
  if (action === 'read' || action === 'read_profile') return 'read'

  return Object.keys(args).some((key) => AI_PROFILE_UPDATE_ARGUMENT_KEYS.has(key))
    ? 'update'
    : 'read'
}

function resolveProfileOperation(
  resultOperation?: string,
  args?: Record<string, unknown>
): 'read' | 'update' {
  const normalizedResultOperation = normalizeOperationToken(resultOperation)
  if (normalizedResultOperation === 'update') return 'update'
  if (normalizedResultOperation === 'read') return 'read'
  return inferOperationFromArguments(args)
}

function operationLabel(operation: string): string {
  return operation === 'update' ? 'UPDATE' : 'READ'
}

function resolveProfileImageUrl(result: AIProfileResult): string | null {
  const candidates: Array<unknown> = [
    result.profile?.profile_image_url,
    (result as Record<string, unknown>)?.profile_image_url,
    (result as Record<string, unknown>)?.image_url,
    (result as Record<string, unknown>)?.avatar_url,
    ((result as Record<string, unknown>)?.profile as Record<string, unknown> | undefined)?.image_url,
  ]

  for (const candidate of candidates) {
    if (typeof candidate !== 'string') continue
    const normalized = normalizeProfileImageCandidate(candidate)
    if (normalized) return normalized
  }
  return null
}

function parseIsoTimestamp(value: unknown): number | null {
  if (typeof value !== 'string' || value.trim().length === 0) return null
  const ts = Date.parse(value)
  return Number.isFinite(ts) ? ts : null
}

function shouldApplyProfilePatch(
  incomingUpdatedAt: unknown,
  currentUpdatedAt: unknown
): boolean {
  const incomingTs = parseIsoTimestamp(incomingUpdatedAt)
  const currentTs = parseIsoTimestamp(currentUpdatedAt)
  if (incomingTs === null) return true
  if (currentTs === null) return true
  return incomingTs >= currentTs
}

function AIProfileStyle({ block, expanded: propExpanded, setExpanded: propSetExpanded }: AIProfileStyleProps) {
  const [localExpanded, setLocalExpanded] = useState(false)
  const expanded = propExpanded ?? localExpanded
  const setExpanded = propSetExpanded ?? setLocalExpanded
  const {
    aiInstances,
    currentAI,
    updateAIInstance,
  } = useStore(
    (state) => ({
      aiInstances: (state as any).aiInstances as Array<{
        ai_instance_id?: string
        name?: string
        description?: string | null
        purpose?: string | null
        profile_image_url?: string | null
        updated_at?: string | null
      }> | undefined,
      currentAI: (state as any).currentAI as {
        ai_instance_id?: string
        name?: string
        description?: string | null
        purpose?: string | null
        profile_image_url?: string | null
        updated_at?: string | null
      } | null | undefined,
      updateAIInstance: (state as any).updateAIInstance as
        | ((aiInstanceId: string, updates: Record<string, unknown>) => void)
        | undefined,
    }),
    shallow
  )

  const result = useMemo(() => parseResult(block.result), [block.result])
  const appliedSignatureRef = useRef<string | null>(null)
  const isRunning = block.status === 'running' || (!block.completed && block.status !== 'error')
  const isError = block.status === 'error' || result.success === false || Boolean(result.error)
  const profileOperation = useMemo(
    () => resolveProfileOperation(result.operation, block.arguments),
    [result.operation, block.arguments]
  )
  const details = useMemo(
    () => buildDetailMarkdown({ ...result, operation: profileOperation }),
    [result, profileOperation]
  )
  const summary = useMemo(
    () => summaryText(result, profileOperation),
    [result, profileOperation]
  )
  const profileImageUrl = useMemo(() => resolveProfileImageUrl(result), [result])
  const profileImageFallback = useMemo(() => {
    const targetId = result.profile?.ai_instance_id
    if (targetId && Array.isArray(aiInstances)) {
      const matched = aiInstances.find((ai) => ai?.ai_instance_id === targetId)
      const normalized = normalizeProfileImageCandidate(matched?.profile_image_url)
      if (normalized) return normalized
    }

    if (targetId && currentAI?.ai_instance_id === targetId) {
      const normalized = normalizeProfileImageCandidate(currentAI.profile_image_url)
      if (normalized) return normalized
    }

    const currentNormalized = normalizeProfileImageCandidate(currentAI?.profile_image_url)
    if (currentNormalized) return currentNormalized
    return null
  }, [result.profile?.ai_instance_id, aiInstances, currentAI])
  const resolvedProfileImageUrl = profileImageUrl || profileImageFallback
  const [failedAvatarUrl, setFailedAvatarUrl] = useState<string | null>(null)
  const showAvatar = Boolean(resolvedProfileImageUrl) && failedAvatarUrl !== resolvedProfileImageUrl
  const family = 'token' as const
  const summarySignals = [
    profileOperation === 'update' ? (result.changed ? 'changed' : 'unchanged') : 'snapshot',
    result.profile?.category,
    result.profile?.processor_name,
  ]

  useEffect(() => {
    if (isError) return
    if (profileOperation !== 'update') return
    if (!result.profile || !updateAIInstance) return

    const targetId = (result.profile.ai_instance_id || currentAI?.ai_instance_id || '').trim()
    if (!targetId) return

    const patch: Record<string, unknown> = { ai_instance_id: targetId }
    if (typeof result.profile.name === 'string') patch.name = result.profile.name
    if (result.profile.description !== undefined) patch.description = result.profile.description
    if (result.profile.purpose !== undefined) patch.purpose = result.profile.purpose
    if (result.profile.profile_image_url !== undefined) patch.profile_image_url = result.profile.profile_image_url
    if (result.profile.category !== undefined) patch.category = result.profile.category
    if (result.profile.updated_at !== undefined) patch.updated_at = result.profile.updated_at

    const signature = JSON.stringify([targetId, patch.name, patch.description, patch.purpose, patch.profile_image_url, patch.updated_at])
    if (appliedSignatureRef.current === signature) return

    const matchedAI = aiInstances?.find((ai) => ai.ai_instance_id === targetId)
    const currentTarget = matchedAI || (currentAI?.ai_instance_id === targetId ? currentAI : null)
    if (!shouldApplyProfilePatch(patch.updated_at, currentTarget?.updated_at)) {
      appliedSignatureRef.current = signature
      return
    }

    updateAIInstance(targetId, patch)
    appliedSignatureRef.current = signature
  }, [
    aiInstances,
    currentAI,
    isError,
    profileOperation,
    result.profile,
    updateAIInstance,
  ])

  const { mode, chrome } = useToolCallSegmentChrome(family)
  const visualStatus = isError ? 'error' : isRunning ? 'running' : 'done'

  return (
    <div
      className={buildToolCallFamilyRootClassName(chrome, family, visualStatus)}
      data-segment-family={family}
      data-segment-mode={mode}
    >
      <ToolCallSegmentHeader
        chrome={chrome}
        status={visualStatus}
        renderIcon={({ className, size }) => {
          return (
            <AIIdentityAvatar
              aiInstanceId={result.profile?.ai_instance_id || currentAI?.ai_instance_id}
              profileImageUrl={showAvatar ? resolvedProfileImageUrl : null}
              alt={result.profile?.name || 'AI profile'}
              decorative
              size={size}
              imageShape="rounded"
              className={className}
            />
          )
        }}
        label="Self Profile"
        canExpand={block.completed && Boolean(details)}
        expanded={expanded}
        onToggleExpanded={() => setExpanded(!expanded)}
        expandLabel="View detail"
        collapseLabel="Hide detail"
      >
        <span className={clsx('text-[9px] px-1 py-0.5 rounded border font-mono font-medium', isError ? 'border-red-500/30 text-red-300 bg-red-500/12' : 'border-[var(--accent-palette-tag-border)] text-[var(--accent-palette-tag-fg)] bg-[var(--accent-palette-tag-bg)]')}>
          {operationLabel(profileOperation)}
        </span>
        {profileOperation === 'update' && (
          <span
            className={clsx(
              'text-[9px] px-1 py-0.5 rounded border font-mono font-medium',
              result.changed
                ? 'border-emerald-400/35 text-emerald-300 bg-emerald-500/10'
                : 'border-ide-border/70 text-ide-muted bg-ide-panel'
            )}
          >
            {result.changed ? 'CHANGED' : 'UNCHANGED'}
          </span>
        )}
      </ToolCallSegmentHeader>

      <ToolCallFamilySignals family={family} items={summarySignals} />

      <div className={clsx('mt-1 text-[11px] break-words', isError ? 'text-red-300' : 'text-ide-text')}>
        {summary}
      </div>

      <DisclosureMotion open={expanded} className="mt-1.5" bodyClassName="space-y-1.5">
        <div className={buildToolCallFamilySubtlePanelClassName(chrome, family)}>
          <MarkdownRenderer content={details} className="text-[11px]" />
        </div>
      </DisclosureMotion>
    </div>
  )
}

export default memo(AIProfileStyle)
