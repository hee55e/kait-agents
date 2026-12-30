import { useState, useEffect, useCallback, useId, useRef, memo, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { AlertTriangle, X, Trash2, Info, CheckCircle, HelpCircle } from 'lucide-react'
import clsx from 'clsx'
import { useTimeout } from '../../hooks/useTimeout'
import { useOverlayDismissGuard } from './useOverlayDismissGuard'
import { useModalLifecycle } from './modalLifecycle'

// =============================================================================
// Types
// =============================================================================

export type ConfirmVariant = 'danger' | 'warning' | 'info' | 'success' | 'default'

export interface ConfirmModalProps {
  /** 모달 열림 상태 */
  open: boolean
  /** Close 콜백 */
  onClose: () => void
  /** Confirm 콜백 */
  onConfirm: () => void
  /** 제목 */
  title?: string
  /** 메시지 (ReactNode 지원) */
  message?: string | ReactNode
  /** Confirm 버튼 텍스트 */
  confirmText?: string
  /** Cancel 버튼 텍스트 */
  cancelText?: string
  /** 스타일 변형 */
  variant?: ConfirmVariant
  /** "다시 묻지 않음" Save 키 (제공시 체크박스 표시) */
  storageKey?: string
  /** 커스텀 아이콘 (제공시 variant 아이콘 대체) */
  icon?: ReactNode
  /** 로딩 상태 */
  loading?: boolean
  /** Cancel 버튼 숨김 */
  hideCancel?: boolean
}

export interface UseConfirmOptions {
  title?: string
  message?: string | ReactNode
  confirmText?: string
  cancelText?: string
  variant?: ConfirmVariant
  icon?: ReactNode
  hideCancel?: boolean
}

export interface UseConfirmState {
  open: boolean
  title: string
  message: string | ReactNode
  confirmText: string
  cancelText: string
  variant: ConfirmVariant
  icon: ReactNode | null
  loading: boolean
  hideCancel: boolean
  resolve: ((value: boolean) => void) | null
}

interface VariantConfig {
  Icon: typeof Trash2
  iconColor: string
  iconBg: string
  iconGlow: string
  buttonClass: string
  accentGradient: string
}

// =============================================================================
// Constants
// =============================================================================

const variantConfig: Record<ConfirmVariant, VariantConfig> = {
  danger: {
    Icon: Trash2,
    iconColor: 'text-red-400',
    iconBg: 'bg-red-500/10 ring-1 ring-red-500/20',
    iconGlow: 'shadow-[0_0_20px_rgba(239,68,68,0.15)]',
    buttonClass: 'bg-red-500 hover:bg-red-600 text-white',
    accentGradient: 'from-red-500/5 to-transparent',
  },
  warning: {
    Icon: AlertTriangle,
    iconColor: 'text-amber-400',
    iconBg: 'bg-amber-500/10 ring-1 ring-amber-500/20',
    iconGlow: 'shadow-[0_0_20px_rgba(245,158,11,0.15)]',
    buttonClass: 'bg-amber-500 hover:bg-amber-600 text-black',
    accentGradient: 'from-amber-500/5 to-transparent',
  },
  info: {
    Icon: Info,
    iconColor: 'text-blue-400',
    iconBg: 'bg-blue-500/10 ring-1 ring-blue-500/20',
    iconGlow: 'shadow-[0_0_20px_rgba(59,130,246,0.15)]',
    buttonClass: 'bg-blue-500 hover:bg-blue-600 text-white',
    accentGradient: 'from-blue-500/5 to-transparent',
  },
  success: {
    Icon: CheckCircle,
    iconColor: 'text-emerald-400',
    iconBg: 'bg-emerald-500/10 ring-1 ring-emerald-500/20',
    iconGlow: 'shadow-[0_0_20px_rgba(16,185,129,0.15)]',
    buttonClass: 'bg-emerald-500 hover:bg-emerald-600 text-white',
    accentGradient: 'from-emerald-500/5 to-transparent',
  },
  default: {
    Icon: HelpCircle,
    iconColor: 'text-ide-accent',
    iconBg: 'bg-ide-accent/10 ring-1 ring-ide-accent/20',
    iconGlow: 'shadow-[0_0_20px_color-mix(in_oklab,var(--accent-primary)_15%,transparent)]',
    buttonClass: 'bg-ide-accent hover:brightness-110 text-white',
    accentGradient: 'from-ide-accent/5 to-transparent',
  },
}

// =============================================================================
// ConfirmModal Component
// =============================================================================

/**
 * ConfirmModal - 세련된 Confirm 모달
 */
const ConfirmModal = memo(function ConfirmModal({
  open,
  onClose,
  onConfirm,
  title = 'Confirm',
  message = 'Do you want to continue?',
  confirmText = 'Confirm',
  cancelText = 'Cancel',
  variant = 'default',
  storageKey,
  icon: customIcon,
  loading = false,
  hideCancel = false,
}: ConfirmModalProps) {
  const [dontAskAgain, setDontAskAgain] = useState(false)
  const [isClosing, setIsClosing] = useState(false)
  const modalRef = useRef<HTMLDivElement>(null)

  const titleId = `confirm-modal-title-${useId().replace(/:/g, '')}`
  const { set: scheduleClose, clear: clearScheduledClose } = useTimeout()

  const handleClose = useCallback(() => {
    if (loading) return
    setIsClosing(true)
    scheduleClose(() => {
      onClose()
    }, 150)
  }, [onClose, loading, scheduleClose])
  const overlayDismiss = useOverlayDismissGuard(handleClose, { enabled: !loading })

  const handleConfirm = useCallback(() => {
    if (loading) return
    if (storageKey && dontAskAgain) {
      try {
        localStorage.setItem(`kait-confirm-skip-${storageKey}`, 'true')
      } catch {
        // Ignore localStorage errors
      }
    }
    onConfirm()
  }, [storageKey, dontAskAgain, onConfirm, loading])

  const handleEscape = useCallback(() => {
    if (!loading) handleClose()
  }, [handleClose, loading])

  useModalLifecycle({
    open,
    containerRef: modalRef,
    onEscape: loading ? undefined : handleEscape,
    trapFocus: true,
  })

  useEffect(() => {
    if (open) {
      setDontAskAgain(false)
      setIsClosing(false)
    }
    return clearScheduledClose
  }, [clearScheduledClose, open])

  if (!open) return null

  const config = variantConfig[variant] || variantConfig.default
  const IconComponent = customIcon ? null : config.Icon

  const modalContent = (
    <div
      className={clsx(
        'fixed inset-0 z-max flex items-center justify-center p-4',
        isClosing ? 'animate-fade-out' : 'animate-fade-in'
      )}
      onPointerDownCapture={overlayDismiss.onRootPointerDownCapture}
    >
      {/* 배경 오버레이 */}
      <div
        className="modal-backdrop-heavy"
        onPointerDown={overlayDismiss.onOverlayPointerDown}
        onClick={overlayDismiss.onOverlayClick}
      />

      {/* 모달 */}
      <div
        ref={modalRef}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className={clsx(
          'relative w-full max-w-sm overflow-hidden outline-none', // outline-none Add
          'modal-surface-solid rounded-2xl',
          isClosing ? 'animate-scale-out' : 'animate-scale-in'
        )}
        onClick={(e) => e.stopPropagation()}
      >
        {/* 상단 그라데이션 악센트 */}
        <div className={clsx('absolute inset-x-0 top-0 h-32 bg-gradient-to-b pointer-events-none', config.accentGradient)} />

        {/* Close 버튼 */}
        <button
          type="button"
          onClick={handleClose}
          disabled={loading}
          aria-label="Close"
          className={clsx(
            'absolute top-4 right-4 p-1.5 rounded-lg z-10',
            'text-ide-muted hover:text-ide-text hover:bg-ide-hover',
            'transition-all duration-150',
            'focus:outline-none focus:ring-2',
            loading && 'opacity-50 cursor-not-allowed'
          )}
        >
          <X size={16} />
        </button>

        {/* 내용 */}
        <div className="relative p-6 pt-8 text-center">
          {/* 아이콘 */}
          <div
            className={clsx(
              'w-14 h-14 mx-auto mb-5 rounded-2xl flex items-center justify-center',
              'transition-transform duration-300',
              config.iconBg,
              config.iconGlow
            )}
          >
            {customIcon || (IconComponent && <IconComponent size={26} className={config.iconColor} />)}
          </div>

          {/* 제목 */}
          <h3 id={titleId} className="text-lg font-semibold text-ide-text mb-2 tracking-tight">
            {title}
          </h3>

          {/* 메시지 */}
          <div className="label-surface text-sm text-ide-muted leading-relaxed mb-6 max-w-xs mx-auto rounded-xl px-4 py-3">
            {message}
          </div>

          {/* 다시 묻지 않음 체크박스 */}
          {storageKey && (
            <label className="inline-flex items-center gap-2.5 mb-6 cursor-pointer group select-none">
              <div className="relative">
                <input
                  type="checkbox"
                  checked={dontAskAgain}
                  onChange={(e) => setDontAskAgain(e.target.checked)}
                  className="peer sr-only"
                />
                <div
                  className={clsx(
                    'w-4 h-4 rounded border-2 transition-all duration-150',
                    'border-ide-border bg-ide-panel',
                    'peer-checked:border-ide-accent peer-checked:bg-ide-accent',
                    'peer-focus:ring-2 peer-focus:ring-ide-accent/30',
                    'group-hover:border-ide-muted'
                  )}
                >
                  <svg
                    className={clsx(
                      'w-full h-full text-white scale-0 transition-transform duration-150',
                      'peer-checked:scale-100'
                    )}
                    style={{ transform: dontAskAgain ? 'scale(1)' : 'scale(0)' }}
                    viewBox="0 0 16 16"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2.5"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  >
                    <path d="M3.5 8.5L6.5 11.5L12.5 5.5" />
                  </svg>
                </div>
              </div>
              <span className="text-xs text-ide-muted group-hover:text-ide-text transition-colors">
                Do not ask again</span>
            </label>
          )}

          {/* 버튼 */}
          <div className={clsx('flex gap-3', hideCancel && 'justify-center')}>
            {!hideCancel && (
              <button
                onClick={handleClose}
                disabled={loading}
                className={clsx(
                  'flex-1 py-2.5 px-4 rounded-xl font-medium text-sm',
                  'bg-ide-panel border border-ide-border/50',
                  'text-ide-text hover:bg-ide-hover',
                  'transition-all duration-150',
                  'focus:outline-none focus:ring-2 focus:ring-ide-accent/30',
                  loading && 'opacity-50 cursor-not-allowed'
                )}
              >
                {cancelText}
              </button>
            )}
            <button
              onClick={handleConfirm}
              disabled={loading}
              className={clsx(
                'flex-1 py-2.5 px-4 rounded-xl font-medium text-sm',
                'transition-all duration-150',
                'focus:outline-none focus:ring-2 focus:ring-white/30',
                'active:scale-[0.98]',
                config.buttonClass,
                loading && 'opacity-70 cursor-wait'
              )}
            >
              {loading ? (
                <span className="inline-flex items-center gap-2">
                  <svg className="animate-spin w-4 h-4" viewBox="0 0 24 24" fill="none">
                    <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
                    <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
                  </svg>
                  Processing...
                </span>
              ) : (
                confirmText
              )}
            </button>
          </div>
        </div>
      </div>
    </div>
  )

  // Portal로 렌더링하여 z-index 문제 해결
  return createPortal(modalContent, document.body)
})

// =============================================================================
// useConfirm Hook
// =============================================================================

/**
 * useConfirm - Confirm 모달 훅
 *
 * @param storageKey - "다시 묻지 않음" Save 키
 * @returns [confirm 함수, 모달 props, setLoading]
 *
 * 사용법:
 * const [confirm, modalProps] = useConfirm('delete-session')
 *
 * const handleDelete = async () => {
 *   const confirmed = await confirm({
 *     title: 'Delete Confirm',
 *     message: '정말 Delete하시겠습니까?',
 *     variant: 'danger'
 *   })
 *   if (confirmed) { ... }
 * }
 *
 * return <><ConfirmModal {...modalProps} />...</>
 */
export function useConfirm(
  storageKey?: string
): [
    (options?: UseConfirmOptions) => Promise<boolean>,
    ConfirmModalProps,
    (loading: boolean) => void
  ] {
  const [state, setState] = useState<UseConfirmState>({
    open: false,
    title: '',
    message: '',
    confirmText: 'Confirm',
    cancelText: 'Cancel',
    variant: 'default',
    icon: null,
    loading: false,
    hideCancel: false,
    resolve: null,
  })

  const confirm = useCallback((options: UseConfirmOptions = {}): Promise<boolean> => {
    // "다시 묻지 않음" 체크된 경우 바로 true 반환
    if (storageKey) {
      try {
        if (localStorage.getItem(`kait-confirm-skip-${storageKey}`) === 'true') {
          return Promise.resolve(true)
        }
      } catch {
        // Ignore localStorage errors
      }
    }

    return new Promise((resolve) => {
      setState({
        open: true,
        title: options.title || 'Confirm',
        message: options.message || 'Do you want to continue?',
        confirmText: options.confirmText || 'Confirm',
        cancelText: options.cancelText || 'Cancel',
        variant: options.variant || 'default',
        icon: options.icon || null,
        loading: false,
        hideCancel: options.hideCancel || false,
        resolve,
      })
    })
  }, [storageKey])

  const handleClose = useCallback(() => {
    state.resolve?.(false)
    setState((prev) => ({ ...prev, open: false, resolve: null }))
  }, [state.resolve])

  const handleConfirm = useCallback(() => {
    state.resolve?.(true)
    setState((prev) => ({ ...prev, open: false, resolve: null }))
  }, [state.resolve])

  // 로딩 상태 Settings 함수
  const setLoading = useCallback((isLoading: boolean) => {
    setState((prev) => ({ ...prev, loading: isLoading }))
  }, [])

  const modalProps: ConfirmModalProps = {
    open: state.open,
    onClose: handleClose,
    onConfirm: handleConfirm,
    title: state.title,
    message: state.message,
    confirmText: state.confirmText,
    cancelText: state.cancelText,
    variant: state.variant,
    icon: state.icon,
    loading: state.loading,
    hideCancel: state.hideCancel,
    storageKey,
  }

  return [confirm, modalProps, setLoading]
}

// =============================================================================
// Utility Functions
// =============================================================================

/**
 * "다시 묻지 않음" Settings Reset
 * @param storageKey - Save 키
 */
export function resetConfirmPreference(storageKey: string): void {
  try {
    localStorage.removeItem(`kait-confirm-skip-${storageKey}`)
  } catch {
    // Ignore localStorage errors
  }
}

/**
 * 모든 "다시 묻지 않음" Settings Reset
 */
export function resetAllConfirmPreferences(): void {
  try {
    const keys = Object.keys(localStorage).filter((key) =>
      key.startsWith('kait-confirm-skip-')
    )
    keys.forEach((key) => localStorage.removeItem(key))
  } catch {
    // Ignore localStorage errors
  }
}

export default ConfirmModal
