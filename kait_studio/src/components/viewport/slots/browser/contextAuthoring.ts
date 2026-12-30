import type {
  BindingFocusElement,
  ViewportContextEnvelope,
} from '../../../../api/client'
import type { BrowserRuntimeContext } from '../../../binding/browserContext'
import type {
  BrowserBindingInlineAttachment,
  BrowserBindingMode,
  BrowserBindingRequestDetail,
} from '../../../binding/events'
import {
  buildViewportContextEnvelope as buildSharedViewportContextEnvelope,
} from '../../viewportContext'

export interface BrowserAttachmentRow {
  attachment_id: string
  source_kind: 'user_attachment' | 'viewport_context_image'
  label: string
  enabled: boolean
  live: boolean
  removable: boolean
  attachment: BrowserBindingInlineAttachment | null
  previewSrc: string | null
}

function isContextAttachment(value: BrowserBindingInlineAttachment): boolean {
  const filename = String(value.filename || '').trim().toLowerCase()
  if (!filename) return false
  return CONTEXT_ATTACHMENT_FILENAMES.has(filename)
}

export function resolveInitialAttachmentState(
  request: BrowserBindingRequestDetail | null
): {
  userAttachments: BrowserBindingInlineAttachment[]
  contextAttachment: BrowserBindingInlineAttachment | null
  contextImageEnabled: boolean
} {
  const incoming = Array.isArray(request?.attachments) ? request.attachments : EMPTY_ATTACHMENTS
  const contextIndex = incoming.findIndex((attachment) => isContextAttachment(attachment))
  if (contextIndex < 0) {
    return {
      userAttachments: incoming,
      contextAttachment: null,
      contextImageEnabled: false,
    }
  }
  return {
    userAttachments: incoming.filter((_, index) => index !== contextIndex),
    contextAttachment: incoming[contextIndex] || null,
    contextImageEnabled: true,
  }
}

function toAttachmentPreviewSrc(attachment: BrowserBindingInlineAttachment | null | undefined): string | null {
  if (!attachment) return null
  const mime = String(attachment.mime_type || '').trim().toLowerCase()
  const base64 = String(attachment.content_base64 || '').trim()
  if (!mime.startsWith('image/') || base64.length === 0) return null
  return `data:${mime};base64,${base64}`
}

export function toAttachmentId(attachment: BrowserBindingInlineAttachment): string {
  const filename = String(attachment.filename || 'attachment').trim() || 'attachment'
  const mime = String(attachment.mime_type || 'application/octet-stream').trim() || 'application/octet-stream'
  const fingerprint = String(attachment.content_base64 || '').slice(0, 24)
  return `${filename}:${mime}:${fingerprint}`
}

export function buildBrowserAttachmentRows(params: {
  attachments: BrowserBindingInlineAttachment[]
  disabledAttachmentIds: string[]
  mode: BrowserBindingMode
  contextAttachment: BrowserBindingInlineAttachment | null
  contextImageEnabled: boolean
  includeContextRow: boolean
}): BrowserAttachmentRow[] {
  const disabled = new Set(params.disabledAttachmentIds)
  const rows: BrowserAttachmentRow[] = params.attachments.map((attachment) => {
    const attachmentId = toAttachmentId(attachment)
    return {
      attachment_id: attachmentId,
      source_kind: 'user_attachment',
      label: attachment.filename || 'attachment',
      enabled: !disabled.has(attachmentId),
      live: false,
      removable: true,
      attachment,
      previewSrc: toAttachmentPreviewSrc(attachment),
    }
  })

  if (params.mode === 'ask' && params.includeContextRow) {
    rows.push({
      attachment_id: 'viewport-context-image',
      source_kind: 'viewport_context_image',
      label: params.contextAttachment?.filename || 'viewport_context.png',
      enabled: params.contextImageEnabled,
      live: true,
      removable: false,
      attachment: params.contextAttachment,
      previewSrc: toAttachmentPreviewSrc(params.contextAttachment),
    })
  }

  return rows
}

export function buildBrowserViewportContextEnvelope(params: {
  viewportId: string
  mode: BrowserBindingMode
  request: BrowserBindingRequestDetail
  runtimeContext: BrowserRuntimeContext | null
  attachmentRows: BrowserAttachmentRow[]
  contextAttachment: BrowserBindingInlineAttachment | null
}): {
  viewportContext: ViewportContextEnvelope
  enabledAttachments: BrowserBindingInlineAttachment[]
} {
  const runtimeState = params.runtimeContext?.state || {}
  const mergedState = {
    ...(params.request.state || {}),
    ...runtimeState,
  }
  const stateWithMode = {
    ...mergedState,
    generationMode: params.mode,
  }

  const latestFocus = params.runtimeContext ? params.runtimeContext.focusElement : params.request.focusElement
  const focusElement: BindingFocusElement | (Record<string, unknown> & BindingFocusElement) | null = latestFocus
    ? {
        id: latestFocus.id,
        tagName: latestFocus.tagName,
        value: latestFocus.value,
        placeholder: latestFocus.placeholder,
        type: latestFocus.type,
        className: latestFocus.className,
        element_id: latestFocus.id,
        element_type: latestFocus.tagName ? latestFocus.tagName.toLowerCase() : null,
        current_value: latestFocus.value,
        attributes: {
          type: latestFocus.type,
          className: latestFocus.className,
        },
      }
    : null

  const { viewportContext, enabledAttachments } = buildSharedViewportContextEnvelope({
    profile: params.mode === 'ask' ? 'ask' : 'fill',
    viewport: {
      session_id: params.viewportId,
      slot_type: 'browser',
      viewport_id: params.viewportId,
    },
    focusElement,
    state: stateWithMode,
    attachmentRows: params.attachmentRows as Array<BrowserAttachmentRow & { attachment: Record<string, unknown> | null }>,
    screenshotBase64: params.contextAttachment?.content_base64 || null,
  })

  return {
    viewportContext,
    enabledAttachments: enabledAttachments as unknown as BrowserBindingInlineAttachment[],
  }
}

export function buildBrowserChatContextCandidate(params: {
  viewportId: string
  pageUrl: string
  pageTitle?: string | null
}): ViewportContextEnvelope {
  return buildSharedViewportContextEnvelope({
    profile: 'ask',
    viewport: {
      session_id: params.viewportId,
      slot_type: 'browser',
      viewport_id: params.viewportId,
    },
    state: {
      url: params.pageUrl,
      page_title: String(params.pageTitle || '').trim(),
    },
    attachmentRows: [],
  }).viewportContext
}

const EMPTY_ATTACHMENTS: BrowserBindingInlineAttachment[] = []
const CONTEXT_ATTACHMENT_FILENAMES = new Set([
  'context_image.png',
  'page_context.png',
  'viewport_context.png',
  'viewport_context.jpg',
  'viewport_context.jpeg',
])
