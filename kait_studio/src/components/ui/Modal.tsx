import {
  createContext,
  forwardRef,
  memo,
  useCallback,
  useContext,
  useId,
  useRef,
  type ReactNode,
  type HTMLAttributes,
} from 'react'
import { createPortal } from 'react-dom'
import clsx from 'clsx'
import { X } from 'lucide-react'
import { IconButton } from './Button'
import { useOverlayDismissGuard } from './useOverlayDismissGuard'
import { useModalLifecycle } from './modalLifecycle'
import {
  getModalMobileOverlayClass,
  getModalMobileShellClass,
  modalFooterAlignClasses,
  modalSizeClasses,
  modalTransitionClasses,
} from './modal/presentation'
import type {
  ConfirmDialogVariant,
  ModalFooterAlign,
  ModalMobileLayout,
  ModalSize,
  ModalTransition,
} from './modal/types'

// =============================================================================
// Types
// =============================================================================

export type {
  ConfirmDialogVariant,
  ModalFooterAlign,
  ModalMobileLayout,
  ModalSize,
  ModalTransition,
} from './modal/types'

export interface ModalProps extends HTMLAttributes<HTMLDivElement> {
  /** 모달 열림 상태 */
  open: boolean
  /** 모달 Close 핸들러 */
  onClose?: () => void
  /** 모달 제목 (ModalHeader 자동 Create) */
  title?: string
  /** 모달 내용 */
  children?: ReactNode
  /** 모달 크기 */
  size?: ModalSize
  /** 배경 블러 효과 */
  blur?: boolean
  /** 오버레이 클릭 시 Close */
  closeOnOverlay?: boolean
  /** ESC 키 Close */
  closeOnEsc?: boolean
  /** Close 버튼 표시 */
  showCloseButton?: boolean
  /** Tab/Shift+Tab focus를 modal 내부에 유지 */
  trapFocus?: boolean
  /** 오버레이 Add 클래스 */
  overlayClassName?: string
  /** 트랜지션 타입 (default: softLeap) */
  transitionType?: ModalTransition
  /** 모바일 레이아웃 규칙 (default: dialog) */
  mobileLayout?: ModalMobileLayout
}

export interface ModalHeaderProps extends HTMLAttributes<HTMLDivElement> {
  /** 제목 */
  title?: string
  /** 제목 heading id */
  titleId?: string
  /** 부제목 */
  subtitle?: string
  /** 아이콘 */
  icon?: ReactNode
  /** Close 핸들러 */
  onClose?: () => void
  /** 커스텀 내용 */
  children?: ReactNode
}

export interface ModalBodyProps extends HTMLAttributes<HTMLDivElement> {
  /** 내용 */
  children?: ReactNode
}

export interface ModalFooterProps extends HTMLAttributes<HTMLDivElement> {
  /** 내용 */
  children?: ReactNode
  /** 정렬 */
  align?: ModalFooterAlign
}


export interface ModalFocusPortalProps {
  /** Modal에서 useModalFocusPortal()로 받은 scope 값 */
  'data-modal-focus-portal': string
}


const ModalFocusScopeContext = createContext<string | null>(null)

export interface ConfirmDialogProps {
  /** 열림 상태 */
  open: boolean
  /** Close 핸들러 */
  onClose?: () => void
  /** Confirm 핸들러 */
  onConfirm?: () => void
  /** 제목 */
  title?: string
  /** 메시지 */
  message?: string
  /** Confirm 버튼 텍스트 */
  confirmText?: string
  /** Cancel 버튼 텍스트 */
  cancelText?: string
  /** 스타일 변형 */
  variant?: ConfirmDialogVariant
  /** 아이콘 */
  icon?: ReactNode
}

// =============================================================================
// Constants
// =============================================================================

interface VariantStyle {
  iconBg: string
  iconColor: string
  buttonClass: string
}

const variantStyles: Record<ConfirmDialogVariant, VariantStyle> = {
  danger: {
    iconBg: 'bg-ide-error/10',
    iconColor: 'text-ide-error',
    buttonClass: 'btn-danger',
  },
  warning: {
    iconBg: 'bg-ide-warning/10',
    iconColor: 'text-ide-warning',
    buttonClass: 'btn-secondary text-ide-warning',
  },
  default: {
    iconBg: 'bg-ide-accent/10',
    iconColor: 'text-ide-accent',
    buttonClass: 'btn-primary',
  },
}

// =============================================================================
// Modal Component
// =============================================================================

/**
 * Modal Component
 *
 * 포털 기반 모달 컴포넌트 - 접근성 및 애니메이션 지원
 *
 * @example
 * <Modal open={isOpen} onClose={handleClose} title="Settings">
 *   <p>Modal content here</p>
 * </Modal>
 *
 * <Modal open={isOpen} onClose={handleClose} size="lg" blur>
 *   <ModalHeader title="Large Modal" onClose={handleClose} />
 *   <ModalBody>Content</ModalBody>
 *   <ModalFooter>
 *     <Button onClick={handleClose}>Close</Button>
 *   </ModalFooter>
 * </Modal>
 */
const Modal = forwardRef<HTMLDivElement, ModalProps>(function Modal(
  {
    open,
    onClose,
    title,
    children,
    size = 'md',
    blur = false,
    closeOnOverlay = true,
    closeOnEsc = true,
    showCloseButton = true,
    trapFocus = true,
    className,
    overlayClassName,
    transitionType = 'softLeap',
    mobileLayout = 'dialog',
    'aria-label': ariaLabel,
    'aria-labelledby': ariaLabelledBy,
    ...props
  },
  ref
) {
  const modalRef = useRef<HTMLDivElement | null>(null)

  const generatedId = useId().replace(/:/g, '')
  const focusScopeId = `modal-focus-${generatedId}`
  const titleId = title ? `modal-title-${generatedId}` : undefined
  const overlayDismiss = useOverlayDismissGuard(onClose, { enabled: closeOnOverlay })
  const handleEscape = useCallback(() => {
    if (closeOnEsc) onClose?.()
  }, [closeOnEsc, onClose])

  useModalLifecycle({
    open,
    containerRef: modalRef,
    onEscape: closeOnEsc ? handleEscape : undefined,
    focusScopeId,
    trapFocus,
  })

  if (!open) return null

  const mobileOverlayClass = getModalMobileOverlayClass(mobileLayout)
  const mobileShellClass = getModalMobileShellClass(mobileLayout)

  const modalContent = (
    <div
      className={clsx(
        blur ? 'modal-overlay-blur' : 'modal-overlay-heavy',
        'modal-overlay-responsive',
        mobileOverlayClass,
        'animate-fade-in',
        overlayClassName
      )}
      onPointerDownCapture={overlayDismiss.onRootPointerDownCapture}
      onPointerDown={overlayDismiss.onOverlayPointerDown}
      onClick={overlayDismiss.onOverlayClick}
      role="dialog"
      aria-modal={trapFocus || undefined}
      aria-label={!title && !ariaLabelledBy ? ariaLabel : undefined}
      aria-labelledby={titleId ?? ariaLabelledBy}
    >
      <div
        ref={(node) => {
          modalRef.current = node
          if (typeof ref === 'function') ref(node)
          else if (ref) ref.current = node
        }}
        tabIndex={-1}
        data-modal-focus-scope={focusScopeId}
        className={clsx(
          'modal modal-shell-responsive flex min-h-0 flex-col overflow-hidden',
          mobileShellClass,
          modalSizeClasses[size],
          modalTransitionClasses[transitionType],
          className
        )}
        {...props}
      >
        <ModalFocusScopeContext.Provider value={focusScopeId}>
          {title && (
            <ModalHeader
              title={title}
              titleId={titleId}
              onClose={showCloseButton ? onClose : undefined}
            />
          )}
          {children}
        </ModalFocusScopeContext.Provider>
      </div>
    </div>
  )

  return createPortal(modalContent, document.body)
})

// =============================================================================
// ModalHeader Component
// =============================================================================

/**
 * ModalHeader Component
 */
const ModalHeader = memo(function ModalHeader({
  title,
  titleId,
  subtitle,
  icon,
  onClose,
  className,
  children,
}: ModalHeaderProps) {
  return (
    <div
      className={clsx(
        'modal-header-shell shrink-0 flex flex-col gap-3 px-4 py-4 sm:flex-row sm:items-start sm:justify-between sm:px-5',
        className
      )}
    >
      <div className="flex min-w-0 items-start gap-3">
        {icon && (
          <div className="modal-header-icon flex h-10 w-10 items-center justify-center text-ide-accent">
            {icon}
          </div>
        )}
        <div className="min-w-0 flex-1">
          {title && (
            <h2 id={titleId} className="modal-header-title text-base font-semibold text-ide-text sm:text-lg break-words">
              {title}
            </h2>
          )}
          {subtitle && (
            <p className="modal-header-subtitle mt-0.5 text-sm text-ide-muted break-words">{subtitle}</p>
          )}
          {children}
        </div>
      </div>
      {onClose && (
        <IconButton
          icon={<X size={18} />}
          onClick={onClose}
          className="modal-close-button ml-auto flex-shrink-0 self-end sm:self-start -mr-1 -mt-1"
        />
      )}
    </div>
  )
})

// =============================================================================
// ModalBody Component
// =============================================================================

/**
 * ModalBody Component
 */
const ModalBody = memo(function ModalBody({
  className,
  children,
  ...props
}: ModalBodyProps) {
  return (
    <div
      className={clsx('modal-body-shell flex-1 min-h-0 overflow-y-auto scrollbar-thin px-4 py-4 sm:px-5', className)}
      {...props}
    >
      {children}
    </div>
  )
})

// =============================================================================
// ModalFooter Component
// =============================================================================

/**
 * ModalFooter Component
 */
const ModalFooter = memo(function ModalFooter({
  className,
  children,
  align = 'right',
  ...props
}: ModalFooterProps) {
  return (
    <div
      className={clsx(
        'modal-footer-shell modal-footer-stack shrink-0 flex items-center gap-2 px-4 py-4 sm:px-5',
        modalFooterAlignClasses[align],
        className
      )}
      {...props}
    >
      {children}
    </div>
  )
})

// =============================================================================
// ConfirmDialog Component
// =============================================================================

/**
 * ConfirmDialog Component
 *
 * 간단한 Confirm 대화상자
 */
const ConfirmDialog = memo(function ConfirmDialog({
  open,
  onClose,
  onConfirm,
  title = 'Confirm',
  message = 'Are you sure?',
  confirmText = 'Confirm',
  cancelText = 'Cancel',
  variant = 'default',
  icon,
}: ConfirmDialogProps) {
  const styles = variantStyles[variant] || variantStyles.default

  const handleConfirm = (): void => {
    onConfirm?.()
    onClose?.()
  }

  const titleId = `confirm-dialog-title-${useId().replace(/:/g, '')}`

  return (
    <Modal
      open={open}
      onClose={onClose}
      size="sm"
      showCloseButton={false}
      mobileLayout="dialog"
      aria-labelledby={titleId}
    >
      <div className="p-5 text-center sm:p-6">
        {icon && (
          <div
            className={clsx(
              'w-12 h-12 mx-auto mb-4 rounded-full flex items-center justify-center',
              styles.iconBg
            )}
          >
            <span className={styles.iconColor}>{icon}</span>
          </div>
        )}
        <h3 id={titleId} className="text-lg font-semibold text-ide-text mb-2">{title}</h3>
        <p className="text-sm text-ide-muted mb-6">{message}</p>
        <div className="flex flex-col-reverse gap-3 sm:flex-row">
          <button onClick={onClose} className="btn-secondary flex-1 py-2.5">
            {cancelText}
          </button>
          <button
            onClick={handleConfirm}
            className={clsx('flex-1 py-2.5', styles.buttonClass)}
          >
            {confirmText}
          </button>
        </div>
      </div>
    </Modal>
  )
})

export function useModalFocusScope(): string | undefined {
  return useContext(ModalFocusScopeContext) ?? undefined
}

export function useModalFocusPortal(): ModalFocusPortalProps | Record<string, never> {
  const focusScopeId = useModalFocusScope()
  return focusScopeId ? { 'data-modal-focus-portal': focusScopeId } : {}
}

// =============================================================================
// Exports
// =============================================================================

export default memo(Modal)
export { Modal, ModalHeader, ModalBody, ModalFooter, ConfirmDialog }
