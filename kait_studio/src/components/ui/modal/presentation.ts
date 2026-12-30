import type {
  ModalFooterAlign,
  ModalMobileLayout,
  ModalSize,
  ModalTransition,
} from './types'

export const modalSizeClasses: Record<ModalSize, string> = {
  xs: 'max-w-xs',
  sm: 'max-w-sm',
  md: 'max-w-md',
  lg: 'max-w-lg',
  xl: 'max-w-xl',
  '2xl': 'max-w-2xl',
  '3xl': 'max-w-3xl',
  '4xl': 'max-w-4xl',
  full: 'max-w-[90vw] max-h-[90vh]',
}

export const modalFooterAlignClasses: Record<ModalFooterAlign, string> = {
  left: 'justify-start',
  center: 'justify-center',
  right: 'justify-end',
  between: 'justify-between',
}

export const modalTransitionClasses: Record<ModalTransition, string> = {
  softLeap: 'animate-modal-surface-in gpu-accelerated',
  fade: 'animate-fade-in',
  scale: 'animate-scale-in',
  none: '',
}

export function getModalMobileOverlayClass(mobileLayout: ModalMobileLayout): string {
  if (mobileLayout === 'fullscreen') return 'modal-overlay-fullscreen'
  if (mobileLayout === 'sheet') return 'modal-overlay-sheet'
  return 'modal-overlay-dialog'
}

export function getModalMobileShellClass(mobileLayout: ModalMobileLayout): string | null {
  if (mobileLayout === 'fullscreen') return 'modal-shell-fullscreen'
  if (mobileLayout === 'sheet') return 'modal-shell-sheet'
  return null
}
