export const BROWSER_BINDING_REQUEST_EVENT = 'binding:browser-request'
export const BROWSER_BINDING_APPLY_EVENT = 'binding:browser-apply'

export type BrowserBindingAction = 'ask' | 'fill' | 'hotkey'
export type BrowserBindingMode = 'ask' | 'replace' | 'append'
export type BrowserBindingApplyMode = 'replace' | 'append'

export interface BrowserBindingFocusElement {
  tagName?: string
  id?: string
  className?: string
  placeholder?: string
  value?: string
  type?: string
}

export interface BrowserBindingInlineAttachment {
  type: 'inline_data'
  mime_type: string
  content_base64: string
  filename?: string
}

export interface BrowserBindingRequestDetail {
  action: BrowserBindingAction
  viewportId: string
  viewportType: 'browser'
  mode: BrowserBindingMode
  intent?: string
  focusElement?: BrowserBindingFocusElement | null
  state?: Record<string, unknown>
  attachments?: BrowserBindingInlineAttachment[]
}

export interface BrowserBindingApplyDetail {
  viewportId: string
  payload: string
  mode: BrowserBindingApplyMode
}

export function dispatchBrowserBindingRequest(detail: BrowserBindingRequestDetail): void {
  window.dispatchEvent(
    new CustomEvent<BrowserBindingRequestDetail>(BROWSER_BINDING_REQUEST_EVENT, {
      detail,
    })
  )
}

export function dispatchBrowserBindingApply(detail: BrowserBindingApplyDetail): void {
  window.dispatchEvent(
    new CustomEvent<BrowserBindingApplyDetail>(BROWSER_BINDING_APPLY_EVENT, {
      detail,
    })
  )
}
