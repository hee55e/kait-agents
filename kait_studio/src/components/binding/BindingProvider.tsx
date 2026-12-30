/**
 * BindingProvider - Binding AI 전역 Provider
 *
 * 앱 전역에서 Binding AI 기능을 사용할 수 있게 합니다.
 * - Ctrl+K 키보드 단축키
 * - BindingModal 자동 표시
 * - 현재 Viewport 자동 감지
 *
 * Reference: docs/BINDING_AI_ARCHITECTURE.md - Phase 3
 */
import React, { Suspense, createContext, useContext, useState, useCallback, useEffect, lazy, memo, type ReactNode } from 'react'
import { useBindingKeyboard, type ViewportInfo } from '../../hooks/useBindingKeyboard'
import type { BoundAI } from '../../hooks/useBinding'
import { dataUrlToInlineDataAttachment, fetchUrlToInlineDataAttachment } from '../../services/inlineDataAttachment'
import {
    dispatchBrowserBindingApply,
    dispatchBrowserBindingRequest,
    type BrowserBindingInlineAttachment,
    type BrowserBindingFocusElement,
} from './events'
import { openBrowserLinkFromDesktopContextMenu } from '../common/browser/viewportBridge'

const BindingModal = lazy(() => import('./BindingModal'))

// ============================================================
// Context Types
// ============================================================

export interface BindingContextValue {
    /** 현재 바인딩된 AI */
    boundAI: BoundAI | null
    /** AI 바인딩 */
    bindAI: (ai: BoundAI) => void
    /** AI 바인딩 Clear */
    unbindAI: () => void
    /** Binding 모달 수동 열기 */
    openBindingModal: (viewportInfo?: Partial<ViewportInfo>) => void
    /** Binding 모달 Close */
    closeBindingModal: () => void
    /** 기본 Apply 콜백 Settings */
    setApplyCallback: (callback: ((payload: string) => void) | null) => void
}

export const BindingContext = createContext<BindingContextValue | null>(null)

// ============================================================
// Provider Props
// ============================================================

export interface BindingProviderProps {
    children: ReactNode
    /** 키보드 단축키 Enable (default: true) */
    enableKeyboard?: boolean
    /** 커스텀 핫키 (default: 'Ctrl+K') */
    hotkey?: string
}

type RichViewportInfo = Partial<ViewportInfo> & { richContext?: Record<string, unknown> }

function toBrowserFocusElement(
    value: ViewportInfo['focusedElement'] | null | undefined
): BrowserBindingFocusElement | null {
    if (!value) return null
    return {
        tagName: value.tagName,
        id: value.id,
        className: value.className,
        placeholder: value.placeholder,
        value: value.value,
        type: value.type,
    }
}

function toBrowserState(value: RichViewportInfo | null | undefined): Record<string, unknown> {
    if (!value?.richContext || typeof value.richContext !== 'object') {
        return {}
    }
    return value.richContext
}

function resolveFocusedViewportFromDom(): Partial<ViewportInfo> | null {
    const activeElement = document.activeElement as HTMLElement | null
    const viewportContainer = activeElement?.closest('[data-viewport-id]') as HTMLElement | null
    if (!viewportContainer) return null

    const viewportId = viewportContainer.getAttribute('data-viewport-id') || ''
    if (!viewportId) return null

    const viewportType = viewportContainer.getAttribute('data-viewport-type') || 'unknown'
    const focusedElement = activeElement && activeElement !== document.body
        ? {
            tagName: activeElement.tagName.toLowerCase(),
            id: activeElement.id || undefined,
            className: activeElement.className || undefined,
            placeholder: (activeElement as HTMLInputElement).placeholder || undefined,
            value: (activeElement as HTMLInputElement).value || undefined,
            type: (activeElement as HTMLInputElement).type || undefined,
        }
        : null

    return {
        viewportId,
        viewportType,
        focusedElement,
    }
}

// ============================================================
// Provider Component
// ============================================================

export const BindingProvider = memo(function BindingProvider({
    children,
    enableKeyboard = true,
    hotkey = 'Ctrl+K',
}: BindingProviderProps) {
    // 바인딩된 AI
    const [boundAI, setBoundAI] = useState<BoundAI | null>(null)

    // 현재 Viewport Info (모달용)
    const [currentViewportInfo, setCurrentViewportInfo] = useState<ViewportInfo | null>(null)

    // Apply 콜백
    const [applyCallback, setApplyCallbackState] = useState<((payload: string) => void) | null>(null)

    // 키보드 훅 콜백
    const handleTrigger = useCallback(async (info: ViewportInfo): Promise<boolean> => {
        // Browser Viewport: hand off to the canonical viewport/browser renderer.
        if (info.viewportType === 'browser' && info.viewportId && info.viewportId !== 'unknown') {
            const container = document.activeElement?.closest(`[data-viewport-id="${info.viewportId}"]`) ?? null
            const staticContext = {
                url: container?.getAttribute('data-url') || '',
                title: container?.getAttribute('data-title') || '',
            }

            const richContext = {
                ...staticContext,
                context: {}
            }

            dispatchBrowserBindingRequest({
                action: 'hotkey',
                viewportId: info.viewportId,
                viewportType: 'browser',
                mode: 'ask',
                focusElement: toBrowserFocusElement(info.focusedElement),
                state: richContext,
            })
            return false
        }
        setCurrentViewportInfo(info)
        return true
    }, [])

    // 키보드 훅
    const {
        isBindingModalOpen,
        currentViewportInfo: keyboardViewportInfo,
        openBindingModal: openFromKeyboard,
        closeBindingModal,
    } = useBindingKeyboard({
        enabled: enableKeyboard,
        hotkey,
        onTrigger: handleTrigger,
    })

    // ==================== Electron IPC Binding AI Events ====================
    // Browser context menu events are bridged to viewport-local bubble requests.
    useEffect(() => {
        const kaitDesktop = (window as any).kaitDesktop
        if (!kaitDesktop?.bindingAI) {
            return
        }

        console.log('[BindingProvider] Setting up Electron IPC listeners')

        // Helper to resolve viewport ID from DOM if IPC sends generic default
        const resolveViewportId = (providedId: string | undefined): string => {
            if (providedId && providedId !== 'browser_default' && providedId !== 'unknown') {
                return providedId
            }
            // Fallback: Try to find ID from currently focused element (webview wrapper)
            const active = document.activeElement
            const container = active?.closest('[data-viewport-id]')
            const domId = container?.getAttribute('data-viewport-id')

            if (domId) {
                console.log('[BindingProvider] Resolved IPC ID to DOM ID:', providedId, '->', domId)
                return domId
            }
            return providedId || 'browser_default'
        }

        const buildStateFromContextMenu = (data: any): Record<string, unknown> => ({
            url: String(data?.pageURL || ''),
            title: String(data?.pageTitle || ''),
            selection: String(data?.selectionText || ''),
            linkURL: String(data?.linkURL || ''),
            srcURL: String(data?.srcURL || ''),
            mediaType: String(data?.mediaType || ''),
            context: {},
        })

        // "Ask AI to Fill" from context menu -> viewport local bubble
        const unsubFill = kaitDesktop.bindingAI.onFill((data: any) => {
            console.log('[BindingProvider] Received binding-ai-fill:', data)
            const resolvedId = resolveViewportId(data.viewportId)

            dispatchBrowserBindingRequest({
                action: 'fill',
                viewportId: resolvedId,
                viewportType: 'browser',
                mode: 'replace',
                intent: String(data.selectionText || ''),
                focusElement: {
                    tagName: 'input',
                    id: 'webview-input',
                    value: data.selectionText || '',
                    placeholder: '',
                },
                state: buildStateFromContextMenu(data),
            })
        })

        // "Ask AI about..." from context menu -> viewport local bubble
        const unsubAsk = kaitDesktop.bindingAI.onAsk(async (data: any) => {
            console.log('[BindingProvider] Received binding-ai-ask:', data)
            const resolvedId = resolveViewportId(data.viewportId)

            // Handle Image Attachments (if srcURL provided)
            const attachments: BrowserBindingInlineAttachment[] = []
            if (data.srcURL) {
                try {
                    console.log('[BindingProvider] Fetching image from URL:', data.srcURL)
                    const attachment = await fetchUrlToInlineDataAttachment(String(data.srcURL), 'context_image.png')
                    attachments.push(attachment)
                } catch (e) {
                    console.error('[BindingProvider] Failed to fetch context image:', e)
                }
            }

            // Handle Page Screenshot (from capturePage)
            if (data.screenshot) {
                try {
                    attachments.push(
                        dataUrlToInlineDataAttachment(String(data.screenshot), 'page_context.png')
                    )
                } catch (e) {
                    console.error('[BindingProvider] Failed to process screenshot:', e)
                }
            }

            dispatchBrowserBindingRequest({
                action: 'ask',
                viewportId: resolvedId,
                viewportType: 'browser',
                mode: 'ask',
                focusElement: {
                    tagName: (data.mediaType === 'image' || data.mediaType === 'page') ? 'image' : 'selection',
                    id: 'webview-selection',
                    value: data.selectionText || '',
                    placeholder: '',
                },
                attachments,
                state: buildStateFromContextMenu(data),
            })
        })

        const unsubOpenLink = kaitDesktop.bindingAI.onOpenLink?.((data: any) => {
            const openedInstanceId = openBrowserLinkFromDesktopContextMenu({
                url: String(data?.url || ''),
                target: data?.target === 'new_viewport' ? 'new_viewport' : 'new_tab',
            })
            if (!openedInstanceId) {
                console.warn('[BindingProvider] Failed to open browser link from desktop context menu:', data)
            }
        })

        return () => {
            unsubFill?.()
            unsubAsk?.()
            unsubOpenLink?.()
        }
    }, [])

    /**
     * AI 바인딩
     */
    const bindAI = useCallback((ai: BoundAI) => {
        setBoundAI(ai)
    }, [])

    /**
     * AI 바인딩 Clear
     */
    const unbindAI = useCallback(() => {
        setBoundAI(null)
    }, [])

    /**
     * 모달 열기 (수동)
     */
    const openBindingModal = useCallback((viewportInfo?: Partial<ViewportInfo>) => {
        const resolvedInfo = viewportInfo || resolveFocusedViewportFromDom()

        if (
            resolvedInfo?.viewportType === 'browser' &&
            resolvedInfo.viewportId &&
            resolvedInfo.viewportId !== 'unknown' &&
            resolvedInfo.viewportId !== 'default'
        ) {
            dispatchBrowserBindingRequest({
                action: 'hotkey',
                viewportId: resolvedInfo.viewportId,
                viewportType: 'browser',
                mode: 'ask',
                focusElement: toBrowserFocusElement(resolvedInfo.focusedElement),
                state: toBrowserState(resolvedInfo as RichViewportInfo),
            })
            return
        }

        if (resolvedInfo) {
            setCurrentViewportInfo({
                viewportId: resolvedInfo.viewportId || 'manual',
                viewportType: resolvedInfo.viewportType || 'unknown',
                focusedElement: resolvedInfo.focusedElement || null,
            })
        }

        openFromKeyboard()
    }, [openFromKeyboard])

    /**
     * Apply 콜백 Settings
     */
    const setApplyCallback = useCallback((callback: ((payload: string) => void) | null) => {
        setApplyCallbackState(() => callback)
    }, [])

    // 현재 사용할 Viewport Info
    const activeViewportInfo = currentViewportInfo || keyboardViewportInfo

    /**
     * 내장 Apply 로직 - Viewport에 결과 Apply
     */
    const handleApply = useCallback(async (payload: string, mode: 'replace' | 'append' = 'replace') => {
        // 외부 콜백이 있으면 우선 사용
        if (applyCallback) {
            applyCallback(payload)
            return
        }

        // 내장 Apply 로직
        // IMPORTANT: Use the viewportId captured when the modal was opened.
        // Do NOT use document.activeElement fallback here - it points to the modal, not the original viewport.
        const viewportId = activeViewportInfo?.viewportId
        const viewportType = activeViewportInfo?.viewportType

        if (!viewportId || viewportId === 'unknown' || viewportId === 'default') {
            console.warn('[BindingProvider] No valid viewport to apply to:', viewportId)
            navigator.clipboard?.writeText(payload)
            return
        }

        // Viewport 타입별 Apply 로직
        switch (viewportType) {
            case 'browser': {
                dispatchBrowserBindingApply({
                    viewportId,
                    payload,
                    mode: mode === 'append' ? 'append' : 'replace',
                })
                break
            }
            case 'terminal': {
                // 터미널 Input 이벤트 발생
                const viewport = document.querySelector(`[data-viewport-id="${viewportId}"]`)
                const event = new CustomEvent('binding:terminal-input', {
                    bubbles: true,
                    detail: { payload, autoExecute: false }
                })
                viewport?.dispatchEvent(event)
                break
            }
            case 'file': {
                // 에디터 삽입 이벤트 발생
                const viewport = document.querySelector(`[data-viewport-id="${viewportId}"]`)
                const event = new CustomEvent('binding:editor-insert', {
                    bubbles: true,
                    detail: { payload, mode: 'insert' }
                })
                viewport?.dispatchEvent(event)
                break
            }
            default:
                // 기타 타입은 클립보드에 Copy
                navigator.clipboard?.writeText(payload)
        }

        console.log('[BindingProvider] Applied to viewport:', viewportType, payload.substring(0, 50))
    }, [applyCallback, activeViewportInfo])

    const contextValue: BindingContextValue = {
        boundAI,
        bindAI,
        unbindAI,
        openBindingModal,
        closeBindingModal,
        setApplyCallback,
    }

    return (
        <BindingContext.Provider value={contextValue}>
            {children}

            <Suspense fallback={null}>
                {isBindingModalOpen ? (
                    <BindingModal
                        open={isBindingModalOpen}
                        onClose={closeBindingModal}
                        viewportId={activeViewportInfo?.viewportId || 'unknown'}
                        viewportType={activeViewportInfo?.viewportType || 'unknown'}
                        focusElement={activeViewportInfo?.focusedElement ? {
                            element_id: activeViewportInfo.focusedElement.id,
                            element_type: activeViewportInfo.focusedElement.tagName,
                            current_value: activeViewportInfo.focusedElement.value,
                            placeholder: activeViewportInfo.focusedElement.placeholder,
                        } : undefined}
                        // Pass rich context (URL, Title, Nearby text) into the extra state
                        state={(activeViewportInfo as any)?.richContext || {}}
                        initialAttachments={activeViewportInfo?.attachments}
                        boundAI={boundAI}
                        onApply={handleApply}
                    />
                ) : null}
            </Suspense>
        </BindingContext.Provider>
    )
})

// ============================================================
// Hook
// ============================================================

/**
 * useBindingContext - Binding Context 사용 훅
 */
export function useBindingContext(): BindingContextValue {
    const context = useContext(BindingContext)
    if (!context) {
        throw new Error('useBindingContext must be used within a BindingProvider')
    }
    return context
}

/**
 * useOptionalBindingContext - viewport-local consumers can degrade safely
 *
 * Some viewport surfaces may be mounted outside the global BindingProvider
 * boundary or temporarily observe a mismatched context identity during dev HMR.
 * Those consumers must not hard-crash the viewport tree.
 */
export function useOptionalBindingContext(): BindingContextValue | null {
    return useContext(BindingContext)
}

export default BindingProvider
