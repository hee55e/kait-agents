import type {
  BindingFocusElement,
  ViewportAttachmentManifest,
  ViewportContextEnvelope,
  ViewportContextViewport,
} from '../../api/client'

export interface ViewportAttachmentRowLike<Attachment = Record<string, unknown> | null> {
  attachment_id: string
  source_kind: string
  label: string
  enabled: boolean
  live: boolean
  removable: boolean
  attachment: Attachment | null
}

type UnknownRecord = Record<string, unknown>

export function normalizeViewportContextText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

export function asViewportContextRecord(value: unknown): UnknownRecord | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  return value as UnknownRecord
}

export function freezeViewportAttachmentManifest(
  rows: Array<Pick<ViewportAttachmentRowLike, 'attachment_id' | 'source_kind' | 'label' | 'enabled'>>
): ViewportAttachmentManifest {
  const frozen_at = new Date().toISOString()
  return {
    frozen_at,
    rows: rows.map((row) => ({
      attachment_id: row.attachment_id,
      source_kind: row.source_kind,
      label: row.label,
      enabled: row.enabled,
    })),
  }
}

export function collectEnabledViewportAttachments<Attachment = Record<string, unknown>>(
  rows: Array<Pick<ViewportAttachmentRowLike<Attachment>, 'enabled' | 'attachment'>>,
): Attachment[] {
  return rows.flatMap((row) => (row.enabled && row.attachment ? [row.attachment] : []))
}

export function buildViewportContextEnvelope(params: {
  profile: string
  viewport: ViewportContextViewport
  focusElement?: BindingFocusElement | UnknownRecord | null
  state?: UnknownRecord
  attachmentRows?: Array<ViewportAttachmentRowLike<Record<string, unknown>>>
  screenshotBase64?: string | null
  meta?: UnknownRecord
}): {
  viewportContext: ViewportContextEnvelope
  enabledAttachments: Array<Record<string, unknown>>
} {
  const attachmentRows = Array.isArray(params.attachmentRows) ? params.attachmentRows : []
  const attachment_manifest = freezeViewportAttachmentManifest(attachmentRows)
  const enabledAttachments = collectEnabledViewportAttachments(attachmentRows).map((attachment) => ({ ...attachment }))
  const generatedAt = normalizeViewportContextText(attachment_manifest.frozen_at) || new Date().toISOString()

  const viewportContext: ViewportContextEnvelope = {
    context_version: 'v1',
    profile: params.profile,
    viewport: {
      session_id: params.viewport.session_id,
      slot_type: params.viewport.slot_type,
      viewport_id: params.viewport.viewport_id,
    },
    focus_element: params.focusElement ? { ...params.focusElement } : null,
    state: params.state ? { ...params.state } : {},
    attachments: enabledAttachments,
    attachment_manifest,
    ...(params.screenshotBase64 ? { screenshot_base64: params.screenshotBase64 } : {}),
    meta: {
      generated_at: generatedAt,
      truncated: false,
      budget: {},
      ...(params.meta || {}),
    },
  }

  return {
    viewportContext,
    enabledAttachments,
  }
}

export function coerceViewportContextEnvelope(value: unknown): ViewportContextEnvelope | null {
  const record = asViewportContextRecord(value)
  const viewport = asViewportContextRecord(record?.viewport)
  const sessionId = normalizeViewportContextText(viewport?.session_id)
  const slotType = normalizeViewportContextText(viewport?.slot_type)
  if (!record || !viewport || !sessionId || !slotType) return null

  const viewportId = normalizeViewportContextText(viewport?.viewport_id) || sessionId
  const attachments = Array.isArray(record.attachments)
    ? record.attachments.filter((entry): entry is Record<string, unknown> => Boolean(asViewportContextRecord(entry)))
    : []
  const focusElement = asViewportContextRecord(record.focus_element)
  const state = asViewportContextRecord(record.state) || {}
  const attachmentManifest = asViewportContextRecord(record.attachment_manifest)
  const meta = asViewportContextRecord(record.meta)
  const screenshotBase64 = normalizeViewportContextText(record.screenshot_base64) || null

  return {
    ...record,
    viewport: {
      session_id: sessionId,
      slot_type: slotType,
      viewport_id: viewportId,
    },
    focus_element: focusElement ? { ...focusElement } : null,
    state: { ...state },
    attachments: attachments.map((attachment) => ({ ...attachment })),
    attachment_manifest: attachmentManifest ? { ...attachmentManifest } : undefined,
    ...(screenshotBase64 ? { screenshot_base64: screenshotBase64 } : {}),
    ...(meta ? { meta: { ...meta } } : {}),
  } as ViewportContextEnvelope
}

export function extractViewportContextTransportAttachments(
  viewportContext: unknown,
): Array<Record<string, unknown>> {
  const envelope = coerceViewportContextEnvelope(viewportContext)
  if (!envelope) return []
  return Array.isArray(envelope.attachments)
    ? envelope.attachments
        .filter((attachment): attachment is Record<string, unknown> => Boolean(asViewportContextRecord(attachment)))
        .map((attachment) => ({ ...attachment }))
    : []
}
