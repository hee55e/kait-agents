/**
 * BindingModal - Binding AI Input 모달
 *
 * Ctrl+K로 트리거되어 Intent를 Input받고 AI에게 Fill 요청을 보냅니다.
 * 
 * Features:
 * - Intent Input
 * - AI Select 드롭다운
 * - Fill 결과 미리보기
 * - 자동 Apply 옵션
 * 
 * Reference: docs/BINDING_AI_ARCHITECTURE.md - Phase 3
 */
import React, { useState, useCallback, useRef, useEffect, memo } from 'react'
import { createPortal } from 'react-dom'
import { Sparkles, Loader2, Check, X, Wand2, AlertCircle, ChevronDown, Bot, Paperclip, Square } from 'lucide-react'
import BlockRenderer, { type BlockData } from '../chat/BlockRenderer'
import MarkdownRenderer from '../common/MarkdownRenderer'
import clsx from 'clsx'
import { useBinding, type BoundAI } from '../../hooks/useBinding'
import apiClient from '../../api/client'
import { loadAIInstancesCached } from '../../resources/aiCatalogResource'
import useStore from '../../stores/useStore'
import { useOverlayDismissGuard } from '../ui/useOverlayDismissGuard'

const EMPTY_ATTACHMENTS: any[] = []

// ============================================================
// Types
// ============================================================

export interface BindingModalProps {
    /** 모달 열림 상태 */
    open: boolean
    /** 모달 Close 핸들러 */
    onClose: () => void
    /** 현재 Viewport Info */
    viewportId: string
    viewportType: string
    /** 포커스된 요소 Info */
    focusElement?: {
        element_id?: string
        element_type?: string
        current_value?: string
        placeholder?: string
    } | null
    /** Viewport 상태 */
    state?: Record<string, unknown>
    /** 바인딩된 AI (Select) */
    boundAI?: BoundAI | null
    /** Fill 결과 Apply 콜백 */
    /** Fill 결과 Apply 콜백 */
    onApply?: (payload: string, mode?: 'replace' | 'append') => void
    /** 초기 Attachment 목록 */
    initialAttachments?: any[]
}

// ============================================================
// Component
// ============================================================

export const BindingModal = memo(function BindingModal({
    open,
    onClose,
    viewportId,
    viewportType,
    focusElement,
    state = {},
    boundAI: propBoundAI,
    onApply,
    initialAttachments = EMPTY_ATTACHMENTS,
}: BindingModalProps) {
    const [intent, setIntent] = useState('')
    const [selectedAI, setSelectedAI] = useState<BoundAI | null>(propBoundAI || null)
    const [showAIDropdown, setShowAIDropdown] = useState(false)
    const [localAiInstances, setLocalAiInstances] = useState<any[]>([])
    // Mode State: 'replace' | 'append' | 'ask'
    const [genMode, setGenMode] = useState<'replace' | 'append' | 'ask'>('replace')

    // Attachments
    const [attachments, setAttachments] = useState<any[]>([])
    const fileInputRef = useRef<HTMLInputElement>(null)

    const inputRef = useRef<HTMLTextAreaElement>(null)
    const modalContentRef = useRef<HTMLDivElement>(null)

    // Store에서 aiInstances 가져오기
    const storeAiInstances = useStore(state => state.aiInstances || [])

    // 병합된 AI 목록
    const aiInstances = React.useMemo(() => {
        return storeAiInstances.length > 0 ? storeAiInstances : localAiInstances
    }, [storeAiInstances, localAiInstances])

    // 모달 열릴 때 데이터 로드
    useEffect(() => {
        if (open && storeAiInstances.length === 0) {
            loadAIInstancesCached()
                .then((instances: any) => {
                    if (Array.isArray(instances)) {
                        setLocalAiInstances(instances)
                    }
                })
                .catch((err: any) => console.error('Failed to load AI instances:', err))
        }
    }, [open, storeAiInstances.length])

    const {
        fill,
        fillWithAI,
        stop,
        reset,
        isLoading,
        bindingState,
    } = useBinding()

    // 모달 열릴 때 포커스 및 Reset
    useEffect(() => {
        if (open) {
            setIntent('')

            // Auto-detect mode: If image/page context, default to 'ask'
            const hasImageContext =
                (initialAttachments && initialAttachments.length > 0) ||
                focusElement?.element_type === 'image';

            setGenMode(hasImageContext ? 'ask' : 'replace')

            setAttachments(initialAttachments)
            reset()
            setSelectedAI(propBoundAI || null)
            // 약간의 딜레이 후 포커스
            setTimeout(() => {
                inputRef.current?.focus()
            }, 100)
        }
    }, [open, reset, propBoundAI, focusElement, initialAttachments])

    // Auto-resize textarea
    useEffect(() => {
        if (inputRef.current) {
            inputRef.current.style.height = 'auto'
            inputRef.current.style.height = Math.min(inputRef.current.scrollHeight, 150) + 'px'
        }
    }, [intent])

    // ESC로 Close
    useEffect(() => {
        if (!open) return

        const handleKeyDown = (e: KeyboardEvent) => {
            if (e.key === 'Escape') {
                e.preventDefault()
                onClose()
            }
        }

        document.addEventListener('keydown', handleKeyDown)
        return () => document.removeEventListener('keydown', handleKeyDown)
    }, [open, onClose])

    /**
     * Select file
     */
    const handleFileSelect = useCallback(async (e: React.ChangeEvent<HTMLInputElement>) => {
        if (e.target.files && e.target.files.length > 0) {
            const files = Array.from(e.target.files)
            const newAttachments: any[] = []

            for (const file of files) {
                // Convert to base64
                const base64 = await new Promise<string>((resolve) => {
                    const reader = new FileReader()
                    reader.onloadend = () => resolve(reader.result as string)
                    reader.readAsDataURL(file)
                })

                // Construct InlineDataAttachment format
                newAttachments.push({
                    type: 'inline_data',
                    mime_type: file.type,
                    content_base64: base64.split(',')[1],
                    filename: file.name
                })
            }
            setAttachments(prev => [...prev, ...newAttachments])
            // Switch to Ask mode if image added
            if (files.some(f => f.type.startsWith('image/'))) {
                setGenMode('ask')
            }
            // Reset input
            if (fileInputRef.current) fileInputRef.current.value = ''
        }
    }, [])
    // ... (skip unchanged) ...
    {/* 힌트 및 모드 Select */ }
    <div className="flex items-center justify-between mt-2">
        <p className="text-xs text-ide-muted">
            Press Enter to run • ESC to close
        </p>

        <div className="flex bg-ide-bg rounded-md p-1 border border-ide-border gap-1">
            <button
                type="button"
                onClick={() => setGenMode('ask')}
                className={clsx(
                    'px-2 py-0.5 text-xs rounded transition-colors',
                    genMode === 'ask'
                        ? 'bg-ide-sidebar text-ide-text font-medium border border-ide-border/50'
                        : 'text-ide-muted hover:text-ide-text hover:bg-ide-hover'
                )}
            >
                Ask
            </button>
            <button
                type="button"
                onClick={() => setGenMode('replace')}
                className={clsx(
                    'px-2 py-0.5 text-xs rounded transition-colors',
                    genMode === 'replace'
                        ? 'bg-ide-sidebar text-ide-text font-medium border border-ide-border/50'
                        : 'text-ide-muted hover:text-ide-text hover:bg-ide-hover'
                )}
            >
                Overwrite
            </button>
            <button
                type="button"
                onClick={() => setGenMode('append')}
                className={clsx(
                    'px-2 py-0.5 text-xs rounded transition-colors',
                    genMode === 'append'
                        ? 'bg-ide-sidebar text-ide-text font-medium border border-ide-border/50'
                        : 'text-ide-muted hover:text-ide-text hover:bg-ide-hover'
                )}
            >
                Append
            </button>
        </div>
    </div>

    const handleRemoveAttachment = useCallback((index: number) => {
        setAttachments(prev => prev.filter((_, i) => i !== index))
    }, [])

    const handleStop = useCallback(() => {
        stop()
    }, [stop])

    /**
     * Fill 실행
     */
    const handleSubmit = useCallback(async (e?: React.FormEvent) => {
        e?.preventDefault()

        if ((!intent.trim() && attachments.length === 0) || isLoading) return

        // Pass generationMode in state
        const stateWithMode = {
            ...state,
            generationMode: genMode
        }

        const result = selectedAI
            ? await fillWithAI(
                intent,
                viewportId,
                viewportType,
                selectedAI,
                stateWithMode,
                focusElement ? {
                    element_id: focusElement.element_id,
                    element_type: focusElement.element_type,
                    current_value: focusElement.current_value,
                    placeholder: focusElement.placeholder,
                } : undefined,
                {}, // options
                attachments
            )
            : await fill(
                intent,
                viewportId,
                viewportType,
                stateWithMode,
                focusElement ? {
                    element_id: focusElement.element_id,
                    element_type: focusElement.element_type,
                    current_value: focusElement.current_value,
                    placeholder: focusElement.placeholder,
                } : undefined,
                {}, // options
                attachments
            )

        // Success 시 자동 Apply 가능
        if (result?.success && result.payload && onApply) {
            // 사용자가 직접 Apply 버튼을 눌러야 함 (자동 Apply하지 않음)
        }
    }, [intent, isLoading, viewportId, viewportType, state, focusElement, selectedAI, fill, fillWithAI, onApply, genMode, attachments])

    /**
     * 결과 Apply
     */
    const handleApply = useCallback(() => {
        if (genMode === 'ask') return
        if (bindingState.result?.payload && onApply) {
            onApply(bindingState.result.payload, genMode)
            onClose()
        }
    }, [bindingState.result, onApply, onClose, genMode])

    /**
     * AI Select
     */
    const handleSelectAI = useCallback((ai: BoundAI | null) => {
        setSelectedAI(ai)
        setShowAIDropdown(false)
    }, [])

    // All blocks are rendered via BlockRenderer for consistent rich display
    // (thinking, tools, content with images, etc.) - same as Gallery AI
    const feedbackBlocks = bindingState.blocks

    const overlayDismiss = useOverlayDismissGuard(onClose)
    if (!open) return null

    const modalContent = (
        <div
            className="modal-overlay-heavy modal-overlay-responsive modal-overlay-sheet fixed inset-0 z-portal"
            onPointerDownCapture={overlayDismiss.onRootPointerDownCapture}
        >
            {/* 오버레이 */}
            <div
                className="modal-backdrop-heavy"
                onPointerDown={overlayDismiss.onOverlayPointerDown}
                onClick={overlayDismiss.onOverlayClick}
            />

            {/* 모달 */}
            <div
                ref={modalContentRef}
                className={clsx(
                    'modal-shell-responsive modal-shell-sheet relative w-full max-w-lg',
                    'bg-ide-sidebar',
                    'border border-ide-border',
                    'animate-soft-leap-in',
                    'flex flex-col max-h-[min(78dvh,680px)] sm:max-h-[70vh]'
                )}
            >
                {/* 헤더 */}
                <div className="flex-shrink-0 flex flex-wrap items-center gap-3 border-b border-ide-border px-4 py-3 sm:px-5">
                    <div className="w-8 h-8 rounded-lg bg-category-ai/20 flex items-center justify-center">
                        <Wand2 size={16} className="text-category-ai" />
                    </div>
                    <div className="flex-1">
                        <h3 className="text-sm font-medium text-ide-text">Binding AI</h3>
                        <p className="text-xs text-ide-muted">
                            {viewportType} • {focusElement?.element_type || 'No focus'}
                        </p>
                    </div>

                    {/* AI Select 드롭다운 */}
                    <div className="relative ml-auto w-full sm:ml-0 sm:w-auto">
                        <button
                            type="button"
                            onClick={() => setShowAIDropdown(!showAIDropdown)}
                            className={clsx(
                                'flex items-center gap-2 px-3 py-1.5 rounded-lg',
                                'bg-ide-bg border border-ide-border',
                                'text-sm text-ide-text',
                                'hover:border-category-ai/50 transition-colors',
                                'min-w-[120px] w-full sm:w-auto'
                            )}
                        >
                            <Bot size={14} className="text-category-ai" />
                            <span className="flex-1 text-left truncate">
                                {selectedAI?.name || 'Auto (Default)'}
                            </span>
                            <ChevronDown size={14} className={clsx(
                                'transition-transform text-ide-muted',
                                showAIDropdown && 'rotate-180'
                            )} />
                        </button>

                        {/* AI 드롭다운 메뉴 */}
                        {showAIDropdown && (
                            <div className={clsx(
                                'absolute left-0 right-0 top-full mt-1 z-10 sm:left-auto sm:right-0',
                                'w-full sm:w-56 max-h-60 overflow-y-auto',
                                'bg-ide-sidebar border border-ide-border',
                                'rounded-lg',
                                'text-ide-text'
                            )}>
                                {/* Default AI 옵션 (Auto) */}
                                <button
                                    type="button"
                                    onClick={() => handleSelectAI(null)}
                                    className={clsx(
                                        'w-full px-3 py-2 text-left text-sm',
                                        'flex items-center gap-2',
                                        'hover:bg-ide-hover',
                                        'transition-colors',
                                        !selectedAI ? 'text-category-ai font-medium' : 'text-ide-muted'
                                    )}
                                >
                                    <Bot size={14} />
                                    <span>Auto (User's Default)</span>
                                    {!selectedAI && <Check size={14} className="ml-auto" />}
                                </button>

                                {/* 사용자 AI 목록 */}
                                {aiInstances.length > 0 && (
                                    <>
                                        <div className="border-t border-ide-border my-1" />
                                        {aiInstances.map((ai: any) => {
                                            const id = ai.ai_instance_id || ai.ai_id || ai.id
                                            const isSelected = selectedAI?.ai_instance_id === id
                                            return (
                                                <button
                                                    key={id}
                                                    type="button"
                                                    onClick={() => handleSelectAI({
                                                        ai_instance_id: id,
                                                        name: ai.name,
                                                    })}
                                                    className={clsx(
                                                        'w-full px-3 py-2 text-left text-sm',
                                                        'flex items-center gap-2',
                                                        'hover:bg-ide-hover',
                                                        'transition-colors',
                                                        isSelected ? 'text-category-ai font-medium' : 'text-ide-muted'
                                                    )}
                                                >
                                                    <Bot size={14} />
                                                    <span className="flex-1 truncate">{ai.name}</span>
                                                    {isSelected && (
                                                        <Check size={14} className="ml-auto" />
                                                    )}
                                                </button>
                                            )
                                        })}
                                    </>
                                )}
                            </div>
                        )}
                    </div>
                </div>

                {/* Input Body */}
                <div className="flex-1 overflow-y-auto min-h-0 p-4 sm:p-5 space-y-4">



                    <form onSubmit={handleSubmit} className="relative">
                        {/* Attachments Preview */}
                        {attachments.length > 0 && (
                            <div className="flex flex-wrap gap-2 mb-2 p-2 bg-ide-bg rounded-lg border border-ide-border">
                                {attachments.map((file, i) => (
                                    <div key={i} className="relative group bg-ide-sidebar rounded px-2 py-1 text-xs flex items-center gap-2 border border-ide-border">
                                        {file.mime_type?.startsWith('image/') ? (
                                            <div className="w-5 h-5 rounded overflow-hidden flex-shrink-0 bg-black/20">
                                                <img
                                                    src={`data:${file.mime_type};base64,${file.content_base64}`}
                                                    alt="preview"
                                                    className="w-full h-full object-cover"
                                                />
                                            </div>
                                        ) : (
                                            <Paperclip size={10} className="text-ide-muted" />
                                        )}
                                        <span className="max-w-[100px] truncate text-ide-text">{file.filename || 'Attachment'}</span>
                                        <button
                                            type="button"
                                            onClick={() => handleRemoveAttachment(i)}
                                            className="hover:text-ide-error transition-colors"
                                        >
                                            <X size={12} />
                                        </button>
                                    </div>
                                ))}
                            </div>
                        )}

                        <div className="relative">
                            <textarea
                                ref={inputRef}
                                value={intent}
                                onChange={(e) => setIntent(e.target.value)}
                                onKeyDown={(e) => {
                                    if (e.key === 'Enter' && !e.shiftKey) {
                                        e.preventDefault()
                                        handleSubmit()
                                    }
                                }}
                                placeholder="What should I fill? (e.g., website address...)"
                                className={clsx(
                                    'w-full pl-4 pr-24 py-3',
                                    'rounded-lg',
                                    'border border-ide-border',
                                    'text-ide-text placeholder:text-ide-muted',
                                    'focus:outline-none focus:ring-2 focus:ring-purple-500/30 focus:border-purple-500/50',
                                    'transition-all duration-200 resize-none overflow-hidden max-h-[150px]'
                                )}
                                disabled={isLoading}
                                rows={1}
                            />

                            {/* Actions Right */}
                            <div className="absolute right-2 top-1/2 -translate-y-1/2 flex items-center gap-1">
                                {/* Attachment Trigger */}
                                <input
                                    type="file"
                                    multiple
                                    className="hidden"
                                    ref={fileInputRef}
                                    onChange={handleFileSelect}
                                />
                                <button
                                    type="button"
                                    onClick={() => fileInputRef.current?.click()}
                                    className="p-1.5 text-ide-muted hover:text-ide-text hover:bg-ide-hover rounded-md transition-colors"
                                    title="Attach files"
                                    disabled={isLoading}
                                >
                                    <Paperclip size={16} />
                                </button>

                                {/* Submit */}
                                <button
                                    type={isLoading ? "button" : "submit"}
                                    onClick={isLoading ? handleStop : undefined}
                                    disabled={(!intent.trim() && attachments.length === 0) && !isLoading}
                                    className={clsx(
                                        'px-2 py-1.5 rounded-md',
                                        'text-sm font-medium',
                                        'transition-all duration-200',
                                        (!intent.trim() && attachments.length === 0) && !isLoading
                                            ? 'bg-ide-border text-ide-muted cursor-not-allowed'
                                            : isLoading
                                                ? 'bg-ide-error text-white'
                                                : 'bg-purple-600 text-white hover:bg-purple-500'
                                    )}
                                >
                                    {isLoading ? (
                                        <Square size={12} fill="currentColor" />
                                    ) : (
                                        <Sparkles size={16} />
                                    )}
                                </button>
                            </div>
                        </div>

                        {/* 힌트 및 모드 Select */}
                        <div className="flex items-center justify-between mt-2">
                            <p className="text-xs text-ide-muted">
                                Press Enter to run • ESC to close
                            </p>

                            <div className="flex bg-ide-bg rounded-md p-1 border border-ide-border gap-1">
                                <button
                                    type="button"
                                    onClick={() => setGenMode('ask')}
                                    className={clsx(
                                        'px-2 py-0.5 text-xs rounded transition-colors',
                                        genMode === 'ask'
                                            ? 'bg-ide-sidebar text-ide-text font-medium border border-ide-border/50'
                                            : 'text-ide-muted hover:text-ide-text hover:bg-ide-hover'
                                    )}
                                >
                                    Ask
                                </button>
                                <button
                                    type="button"
                                    onClick={() => setGenMode('replace')}
                                    className={clsx(
                                        'px-2 py-0.5 text-xs rounded transition-colors',
                                        genMode === 'replace'
                                            ? 'bg-ide-sidebar text-ide-text font-medium border border-ide-border/50'
                                            : 'text-ide-muted hover:text-ide-text hover:bg-ide-hover'
                                    )}
                                >
                                    Overwrite
                                </button>
                                <button
                                    type="button"
                                    onClick={() => setGenMode('append')}
                                    className={clsx(
                                        'px-2 py-0.5 text-xs rounded transition-colors',
                                        genMode === 'append'
                                            ? 'bg-ide-sidebar text-ide-text font-medium border border-ide-border/50'
                                            : 'text-ide-muted hover:text-ide-text hover:bg-ide-hover'
                                    )}
                                >
                                    Append
                                </button>
                            </div>
                        </div>
                    </form>

                    {/* AI 응답 영역 - 스트리밍 중에는 blocks, Done 후에는 결과만 표시 */}
                    {(isLoading || bindingState.blocks.length > 0 || bindingState.result || bindingState.error) && (
                        <div className="p-3 rounded-lg border border-ide-border">
                            {bindingState.error ? (
                                /* 에러 */
                                <div className="flex items-center gap-2 text-ide-error">
                                    <AlertCircle size={16} />
                                    <span className="text-sm">{bindingState.error}</span>
                                </div>
                            ) : isLoading ? (
                                /* 스트리밍 중 - blocks 렌더링 */
                                <div className="space-y-2 max-h-60 overflow-auto">
                                    {bindingState.blocks.length > 0 ? (
                                        bindingState.blocks.map((block, index) => (
                                            <BlockRenderer
                                                key={`${block.type}-${index}`}
                                                block={block as unknown as BlockData}
                                                isLast={index === bindingState.blocks.length - 1}
                                                isStreaming={true}
                                            />
                                        ))
                                    ) : (
                                        <div className="flex items-center gap-2 text-ide-muted">
                                            <Loader2 size={14} className="animate-spin" />
                                            <span className="text-sm">Creating...</span>
                                        </div>
                                    )}
                                </div>
                            ) : bindingState.result?.success ? (
                                /* Done - 최종 결과 */
                                <div className="flex items-start justify-between gap-3">
                                    <div className="flex-1 min-w-0">
                                        <div className="flex items-center gap-2 text-ide-success mb-2">
                                            <Check size={16} />
                                            <span className="text-sm font-medium">Done</span>
                                        </div>
                                        <div className="text-sm text-ide-text p-2 rounded max-h-48 overflow-auto prose prose-invert prose-sm max-w-none">
                                            <MarkdownRenderer content={bindingState.result.payload ?? ''} />
                                        </div>
                                    </div>
                                    {onApply && genMode !== 'ask' && bindingState.result.payload && (
                                        <button
                                            onClick={handleApply}
                                            className={clsx(
                                                'flex-shrink-0 px-3 py-1.5 rounded-md',
                                                'bg-ide-success text-white text-sm font-medium',
                                                'transition-colors'
                                            )}
                                        >
                                            Apply
                                        </button>
                                    )}
                                </div>
                            ) : bindingState.result && !bindingState.result.success ? (
                                /* Failed */
                                <div className="flex items-center gap-2 text-ide-warning">
                                    <AlertCircle size={16} />
                                    <span className="text-sm">No result</span>
                                </div>
                            ) : null}
                        </div>
                    )}
                </div>
            </div>
        </div >
    )

    return createPortal(modalContent, document.body)
})

export default BindingModal
