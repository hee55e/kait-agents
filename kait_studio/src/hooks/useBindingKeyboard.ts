/**
 * useBindingKeyboard - Binding AI 키보드 단축키 훅
 *
 * Mod+K (또는 사용자 정의)로 Binding AI를 트리거합니다.
 * 
 * Features:
 * - 글로벌 키보드 단축키 (Mod+K / Ctrl+K / Cmd+K)
 * - 현재 포커스된 Viewport 자동 감지
 * - Binding 모달/팝오버 표시
 * 
 * Reference: docs/BINDING_AI_ARCHITECTURE.md - Phase 3
 */
import { useCallback, useState } from 'react'
import { STUDIO_SHORTCUTS } from '../features/shortcuts/registry'
import { useKeyboardShortcut } from './useKeyboardShortcut'

// ============================================================
// Types
// ============================================================

export interface BindingKeyboardConfig {
    /** 단축키 Enable 여부 */
    enabled?: boolean
    /** 커스텀 키 조합 (default: STUDIO_SHORTCUTS.OPEN_BINDING) */
    hotkey?: string
    /** 콜백: Binding 트리거 시 */
    onTrigger?: (viewportInfo: ViewportInfo) => void | boolean | Promise<void | boolean>
}

export interface ViewportInfo {
    viewportId: string
    viewportType: string
    focusedElement?: FocusedElementInfo | null
    attachments?: any[] // Initial attachments (e.g. from context menu)
}

export interface FocusedElementInfo {
    tagName: string
    id?: string
    className?: string
    placeholder?: string
    value?: string
    type?: string
}

export interface UseBindingKeyboardReturn {
    /** Binding 모달 표시 여부 */
    isBindingModalOpen: boolean
    /** 현재 감지된 Viewport Info */
    currentViewportInfo: ViewportInfo | null
    /** Binding 모달 열기 */
    openBindingModal: (viewportInfo?: ViewportInfo) => void
    /** Binding 모달 Close */
    closeBindingModal: () => void
    /** 수동 트리거 */
    triggerBinding: () => void
}

// ============================================================
// Helper: 현재 포커스된 요소 Info 수집
// ============================================================

function getFocusedElementInfo(): FocusedElementInfo | null {
    const el = document.activeElement
    if (!el || el === document.body) {
        return null
    }

    return {
        tagName: el.tagName.toLowerCase(),
        id: (el as HTMLElement).id || undefined,
        className: (el as HTMLElement).className || undefined,
        placeholder: (el as HTMLInputElement).placeholder || undefined,
        value: (el as HTMLInputElement).value?.substring(0, 500) || undefined,
        type: (el as HTMLInputElement).type || undefined,
    }
}

// ============================================================
// Helper: 현재 Viewport Info 추출 (DOM 기반)
// ============================================================

function getCurrentViewportInfo(): ViewportInfo | null {
    // 현재 포커스된 요소에서 가장 가까운 viewport 컨테이너 찾기
    const activeElement = document.activeElement
    if (!activeElement) {
        return null
    }

    // [data-viewport-id], [data-viewport-type] 속성을 가진 부모 찾기
    const viewportContainer = (activeElement as HTMLElement).closest('[data-viewport-id]')

    if (viewportContainer) {
        const viewportId = viewportContainer.getAttribute('data-viewport-id') || 'unknown'
        const viewportType = viewportContainer.getAttribute('data-viewport-type') || 'unknown'

        return {
            viewportId,
            viewportType,
            focusedElement: getFocusedElementInfo(),
        }
    }

    // data 속성이 없으면 기본값 반환
    return {
        viewportId: 'default',
        viewportType: detectViewportType(activeElement as HTMLElement),
        focusedElement: getFocusedElementInfo(),
    }
}

function detectViewportType(element: HTMLElement): string {
    // 부모 요소들을 순회하며 viewport 타입 추론
    const classNames = element.className?.toLowerCase() || ''
    const parentClasses = element.closest('[class]')?.className?.toLowerCase() || ''

    if (classNames.includes('terminal') || parentClasses.includes('terminal')) {
        return 'terminal'
    }
    if (classNames.includes('browser') || parentClasses.includes('browser')) {
        return 'browser'
    }
    if (classNames.includes('editor') || classNames.includes('monaco') ||
        parentClasses.includes('editor') || parentClasses.includes('monaco')) {
        return 'file'
    }
    if (classNames.includes('graph') || parentClasses.includes('graph')) {
        return 'graph'
    }

    return 'unknown'
}

// ============================================================
// Hook Implementation
// ============================================================

export function useBindingKeyboard(config: BindingKeyboardConfig = {}): UseBindingKeyboardReturn {
    const {
        enabled = true,
        hotkey = STUDIO_SHORTCUTS.OPEN_BINDING,
        onTrigger,
    } = config

    const [isBindingModalOpen, setIsBindingModalOpen] = useState(false)
    const [currentViewportInfo, setCurrentViewportInfo] = useState<ViewportInfo | null>(null)

    /**
     * Binding 트리거
     */
    const triggerBinding = useCallback(async () => {
        const viewportInfo = getCurrentViewportInfo()
        setCurrentViewportInfo(viewportInfo)

        let shouldOpenModal = true
        if (onTrigger && viewportInfo) {
            const triggerResult = await onTrigger(viewportInfo)
            if (triggerResult === false) {
                shouldOpenModal = false
            }
        }

        if (shouldOpenModal) {
            setIsBindingModalOpen(true)
        }
    }, [onTrigger])

    /**
     * 모달 열기
     */
    const openBindingModal = useCallback((viewportInfo?: ViewportInfo) => {
        if (viewportInfo) {
            setCurrentViewportInfo(viewportInfo)
        } else {
            setCurrentViewportInfo(getCurrentViewportInfo())
        }
        setIsBindingModalOpen(true)
    }, [])

    /**
     * 모달 Close
     */
    const closeBindingModal = useCallback(() => {
        setIsBindingModalOpen(false)
        setCurrentViewportInfo(null)
    }, [])

    useKeyboardShortcut({
        shortcut: hotkey,
        onTrigger: () => triggerBinding(),
        enabled,
        target: typeof document !== 'undefined' ? document : null,
        preventDefault: true,
        stopPropagation: true,
        capture: true,
    })

    return {
        isBindingModalOpen,
        currentViewportInfo,
        openBindingModal,
        closeBindingModal,
        triggerBinding,
    }
}

