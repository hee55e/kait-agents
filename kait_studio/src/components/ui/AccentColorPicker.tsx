import { useCallback, useEffect, useRef, useState, memo, type CSSProperties, type HTMLAttributes } from 'react'
import { createPortal } from 'react-dom'
import clsx from 'clsx'

import { useModalFocusScope } from './Modal'
import { Check, Palette, Pipette, RotateCcw } from 'lucide-react'
import {
  ACCENT_PRESETS,
  applyAccentToRoot,
  DEFAULT_ACCENT,
  persistAccent,
  persistCustomAccent,
  readInitialAccent,
  readInitialCustomAccent,
  readRuntimeAccentState,
  type AccentMode,
  type AccentPresetDefinition,
  type AccentPresetMode,
} from '../../theme/accentContract'

// =============================================================================
// Types
// =============================================================================

export type AccentColor = AccentPresetDefinition

export interface RGB {
  r: number
  g: number
  b: number
}

export interface DropdownPosition {
  top: number
  right: number
  maxHeight?: number
}

type SurfaceVariant = 'glass' | 'solid'
type DropdownPlacement = 'auto' | 'bottom-end' | 'top-end'

export interface AccentColorPickerProps extends HTMLAttributes<HTMLDivElement> {
  surfaceVariant?: SurfaceVariant
  preferredPlacement?: DropdownPlacement
  buttonLabel?: string
  panelClassName?: string
}

// =============================================================================
// Constants
// =============================================================================

const ACCENT_COLORS: readonly AccentColor[] = ACCENT_PRESETS

/**
 * Hex to RGB conversion
 */
function hexToRgb(hex: string): RGB | null {
  const result = /^#?([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec(hex)
  return result ? {
    r: parseInt(result[1], 16),
    g: parseInt(result[2], 16),
    b: parseInt(result[3], 16)
  } : null
}

/**
 * Calculate relative luminance for contrast checking
 */
function getLuminance(hex: string): number {
  const rgb = hexToRgb(hex)
  if (!rgb) return 0
  const { r, g, b } = rgb
  const [rs, gs, bs] = [r, g, b].map(c => {
    const normalized = c / 255
    return normalized <= 0.03928 ? normalized / 12.92 : Math.pow((normalized + 0.055) / 1.055, 2.4)
  })
  return 0.2126 * rs + 0.7152 * gs + 0.0722 * bs
}

// =============================================================================
// AccentColorPicker Component
// =============================================================================

/**
 * AccentColorPicker Component
 *
 * 확장된 액센트 컬러 Select UI
 * - 17개 프리셋 컬러 + 커스텀 컬러
 * - Portal로 DOM 최상위에 렌더링 (z-index 충돌 방지)
 * - Native color picker 지원
 * - localStorage 영속성
 */
type PendingAccentApplication = {
  accent: AccentMode
  customColor: string
  persistCustomColor: string | null
}

function AccentColorPicker({
  className,
  surfaceVariant = 'glass',
  preferredPlacement = 'auto',
  buttonLabel = 'Accent Color',
  panelClassName,
}: AccentColorPickerProps) {
  const [isOpen, setIsOpen] = useState(false)
  const [currentAccent, setCurrentAccent] = useState<AccentMode>(() => readInitialAccent())
  const [customColor, setCustomColor] = useState(() => readInitialCustomAccent())
  const [showCustomPicker, setShowCustomPicker] = useState(false)
  const [dropdownPos, setDropdownPos] = useState<DropdownPosition>({ top: 0, right: 0 })
  const buttonRef = useRef<HTMLButtonElement>(null)
  const colorInputRef = useRef<HTMLInputElement>(null)
  const applyFrameRef = useRef<number | null>(null)
  const pendingAccentRef = useRef<PendingAccentApplication | null>(null)

  const modalFocusScope = useModalFocusScope()
  const syncedRuntimeAccentRef = useRef(
    typeof document !== 'undefined'
      ? readRuntimeAccentState(document.documentElement)
      : { accent: readInitialAccent(), customColor: readInitialCustomAccent() }
  )

  const flushPendingAccent = useCallback(() => {
    const pendingAccent = pendingAccentRef.current
    pendingAccentRef.current = null
    if (!pendingAccent) return

    applyAccentToRoot(document.documentElement, pendingAccent.accent, pendingAccent.customColor)
    persistAccent(pendingAccent.accent)
    if (pendingAccent.persistCustomColor) {
      persistCustomAccent(pendingAccent.persistCustomColor)
    }
  }, [])

  const scheduleAccentApply = useCallback((nextAccent: PendingAccentApplication) => {
    pendingAccentRef.current = nextAccent

    if (typeof window === 'undefined') {
      flushPendingAccent()
      return
    }

    if (applyFrameRef.current !== null) return

    applyFrameRef.current = window.requestAnimationFrame(() => {
      applyFrameRef.current = null
      flushPendingAccent()
    })
  }, [flushPendingAccent])

  useEffect(() => {
    return () => {
      if (typeof window === 'undefined' || applyFrameRef.current === null) return
      window.cancelAnimationFrame(applyFrameRef.current)
      applyFrameRef.current = null
    }
  }, [])

  useEffect(() => {
    if (typeof window === 'undefined') return

    const root = document.documentElement

    const syncFromRoot = () => {
      const runtimeAccent = readRuntimeAccentState(root)
      const previousRuntimeAccent = syncedRuntimeAccentRef.current
      const runtimeChanged =
        previousRuntimeAccent.accent !== runtimeAccent.accent ||
        previousRuntimeAccent.customColor !== runtimeAccent.customColor

      if (!runtimeChanged) return

      syncedRuntimeAccentRef.current = runtimeAccent
      setCurrentAccent(runtimeAccent.accent)
      setCustomColor(runtimeAccent.customColor)
    }

    syncedRuntimeAccentRef.current = readRuntimeAccentState(root)
    setCurrentAccent(syncedRuntimeAccentRef.current.accent)
    setCustomColor(syncedRuntimeAccentRef.current.customColor)

    const observer = new MutationObserver(() => {
      syncFromRoot()
    })

    observer.observe(root, {
      attributes: true,
      attributeFilter: ['data-accent', 'style'],
    })

    return () => observer.disconnect()
  }, [])

  const updateDropdownPosition = useCallback(() => {
    if (!buttonRef.current || typeof window === 'undefined') return

    const rect = buttonRef.current.getBoundingClientRect()
    const panelWidth = 280
    const margin = 8
    const viewportWidth = window.innerWidth
    const viewportHeight = window.innerHeight

    const right = Math.max(margin, Math.min(viewportWidth - rect.right, viewportWidth - panelWidth - margin))
    const spaceBelow = Math.max(0, viewportHeight - rect.bottom - margin)
    const spaceAbove = Math.max(0, rect.top - margin)
    const shouldOpenAbove =
      preferredPlacement === 'top-end' ||
      (preferredPlacement === 'auto' && spaceBelow < 300 && spaceAbove > spaceBelow)

    const availableSpace = shouldOpenAbove ? spaceAbove : spaceBelow
    const maxHeight = Math.max(240, Math.min(availableSpace - margin, 520))
    const rawTop = shouldOpenAbove ? rect.top - maxHeight - margin : rect.bottom + margin
    const top = Math.max(margin, Math.min(rawTop, viewportHeight - maxHeight - margin))

    setDropdownPos({ top, right, maxHeight })
  }, [preferredPlacement])

  // 드롭다운 위치 계산
  useEffect(() => {
    if (!isOpen) return

    updateDropdownPosition()
    window.addEventListener('resize', updateDropdownPosition)
    window.addEventListener('scroll', updateDropdownPosition, true)
    return () => {
      window.removeEventListener('resize', updateDropdownPosition)
      window.removeEventListener('scroll', updateDropdownPosition, true)
    }
  }, [isOpen, showCustomPicker, updateDropdownPosition])

  // 프리셋 컬러 Select
  const handleSelect = useCallback((colorId: AccentPresetMode) => {
    setShowCustomPicker(false)
    setIsOpen(false)
    if (currentAccent === colorId) return

    setCurrentAccent(colorId)
    syncedRuntimeAccentRef.current = {
      accent: colorId,
      customColor,
    }
    scheduleAccentApply({
      accent: colorId,
      customColor,
      persistCustomColor: null,
    })
  }, [currentAccent, customColor, scheduleAccentApply])

  // 커스텀 컬러 Apply
  const handleCustomColorChange = useCallback((color: string) => {
    if (currentAccent === 'custom' && customColor === color) return

    setCustomColor(color)
    if (currentAccent !== 'custom') {
      setCurrentAccent('custom')
    }
    syncedRuntimeAccentRef.current = {
      accent: 'custom',
      customColor: color,
    }
    scheduleAccentApply({
      accent: 'custom',
      customColor: color,
      persistCustomColor: color,
    })
  }, [currentAccent, customColor, scheduleAccentApply])

  // Native color picker 열기
  const openNativeColorPicker = useCallback(() => {
    colorInputRef.current?.click()
  }, [])

  // 기본값으로 리셋
  const resetToDefault = useCallback(() => {
    handleSelect(DEFAULT_ACCENT)
  }, [handleSelect])

  const currentPreset = ACCENT_COLORS.find(c => c.id === currentAccent)
  const displayColor = currentAccent === 'custom' ? customColor : currentPreset?.color
  const displayName = currentAccent === 'custom' ? 'Custom' : currentPreset?.name
  const displayDesc = currentAccent === 'custom'
    ? customColor.toUpperCase()
    : currentPreset?.description

  const isLightColor = getLuminance(displayColor || '#3B82F6') > 0.5
  const popupSurfaceClassName = surfaceVariant === 'solid' ? 'popup-surface-solid' : 'popup-surface'
  const popupAnimationClassName = surfaceVariant === 'solid' ? 'animate-fade-in-fast' : 'animate-scale-in origin-top-right'

  return (
    <div className={clsx('relative', className)}>
      {/* 트리거 버튼 */}
      <button
        ref={buttonRef}
        onClick={() => {
          if (!isOpen) updateDropdownPosition()
          setIsOpen(!isOpen)
        }}
        className={clsx(
          'btn-icon group relative',
          isOpen && ''
        )}
        title={buttonLabel}
        aria-label={buttonLabel}
      >
        <Palette size={18} />
        {/* 현재 컬러 인디케이터 */}
        <span
          className="absolute -bottom-0.5 -right-0.5 w-2.5 h-2.5 rounded-full ring-2 ring-ide-bg"
          style={{ backgroundColor: displayColor }}
        />
      </button>

      {/* 드롭다운 패널 - Portal로 body에 렌더링 */}
      {isOpen && createPortal(
        <>
          {/* 백드롭 */}
          <div
            className="fixed inset-0 z-portal-backdrop"
            data-header-menu-keepopen="true"
            onClick={() => setIsOpen(false)}
          />

          {/* 컬러 Select 패널 */}
          <div
            className={clsx(
              'fixed z-portal',
              'w-[280px]',
              popupSurfaceClassName,
              'rounded-xl',
              popupAnimationClassName,
              'flex flex-col overflow-hidden',
              panelClassName
            )}
            style={{
              top: dropdownPos.top,
              right: dropdownPos.right,
              maxHeight: dropdownPos.maxHeight || 480,
            }}
            data-header-menu-keepopen="true"
            data-modal-focus-portal={modalFocusScope}
          >
            {/* 헤더 - 현재 Select 표시 (고정) */}
            <div className="flex-shrink-0 p-4 pb-0">
              <div className="flex items-center gap-3 border-b border-panel-border/60 pb-3">
                <div
                  className="w-10 h-10 rounded-lg flex items-center justify-center"
                  style={{
                    backgroundColor: displayColor,
                    boxShadow: `0 4px 20px ${displayColor}40`
                  }}
                >
                  {currentAccent === 'custom' ? (
                    <Pipette size={18} className={isLightColor ? 'text-gray-800' : 'text-white'} />
                  ) : (
                    <Check size={18} className={isLightColor ? 'text-gray-800' : 'text-white'} />
                  )}
                </div>
                <div className="flex-1 min-w-0">
                  <div className="text-sm font-medium text-ide-text truncate">
                    {displayName}
                  </div>
                  <div className="text-xs text-ide-muted truncate">
                    {displayDesc}
                  </div>
                </div>
                <button
                  onClick={resetToDefault}
                  className="p-1.5 rounded-md hover:bg-ide-hover text-ide-muted hover:text-ide-text transition-colors"
                  title="Reset to default"
                >
                  <RotateCcw size={14} />
                </button>
              </div>
            </div>

            {/* 스크롤 가능한 콘텐츠 영역 - 스크롤바 숨김 */}
            <div className="flex-1 overflow-y-auto px-4 py-4 min-h-0 scrollbar-hidden"
              style={{ scrollbarWidth: 'none', msOverflowStyle: 'none' }}>
              {/* 컬러 그리드 - 프리셋 */}
              <div className="grid grid-cols-6 gap-2 mb-4">
                {ACCENT_COLORS.map((color) => {
                  const isNeutral = color.id === 'neutral'
                  // Neutral has no hue, so a flat grey swatch reads like just
                  // another colour. Show a monochrome light/dark split so it
                  // reads as "no accent colour, adapts to theme".
                  const swatchBackground = isNeutral
                    ? 'linear-gradient(135deg, #ffffff 0 46%, var(--panel-border) 46% 54%, #1b1b1b 54% 100%)'
                    : color.color
                  return (
                  <button
                    key={color.id}
                    onClick={() => handleSelect(color.id)}
                    className={clsx(
                      'group relative w-9 h-9 rounded-lg',
                      'flex items-center justify-center',
                      'transition-all duration-150',
                      'hover:scale-110 hover:z-10',
                      currentAccent === color.id
                        ? 'ring-2 ring-offset-2 ring-offset-[var(--bg-primary)] scale-110 z-10'
                        : 'hover:ring-1 hover:ring-white/30'
                    )}
                    style={{
                      background: swatchBackground,
                      boxShadow: currentAccent === color.id
                        ? `0 4px 16px ${color.color}50`
                        : 'none',
                      '--tw-ring-color': color.color,
                    } as CSSProperties}
                    title={`${color.name} - ${color.description}`}
                  >
                    {currentAccent === color.id && (
                      <Check
                        size={14}
                        className={clsx(
                          'drop-shadow-[0_1px_2px_rgba(0,0,0,0.5)]',
                          getLuminance(color.color) > 0.5 ? 'text-gray-800' : 'text-white'
                        )}
                      />
                    )}
                  </button>
                  )
                })}
              </div>

              {/* 구분선 */}
              <div className="relative my-4">
                <div className="absolute inset-0 flex items-center">
                  <div className="w-full border-t border-panel-border/50"></div>
                </div>
                <div className="relative flex justify-center">
                  <span className="label-surface rounded-full px-2 text-xs text-ide-muted">
                    Custom Color
                  </span>
                </div>
              </div>

              {/* 커스텀 컬러 피커 */}
              <div className="space-y-3">
                {/* 커스텀 컬러 버튼 */}
                <button
                  onClick={() => setShowCustomPicker(!showCustomPicker)}
                  className={clsx(
                    'w-full flex items-center gap-3 p-3 rounded-lg',
                    'border transition-all duration-150',
                    currentAccent === 'custom'
                      ? 'border-ide-accent'
                      : 'border-panel-border hover:border-ide-border hover:bg-ide-hover'
                  )}
                >
                  <div
                    className="w-8 h-8 rounded-lg flex items-center justify-center"
                    style={{
                      backgroundColor: customColor,
                      boxShadow: `inset 0 0 0 1px rgba(255,255,255,0.1)`
                    }}
                  >
                    <Pipette
                      size={14}
                      className={getLuminance(customColor) > 0.5 ? 'text-gray-800' : 'text-white'}
                    />
                  </div>
                  <div className="flex-1 text-left">
                    <div className="text-sm text-ide-text">Choose Your Color</div>
                    <div className="text-xs text-ide-muted font-mono">
                      {customColor.toUpperCase()}
                    </div>
                  </div>
                  {currentAccent === 'custom' && (
                    <Check size={16} className="text-ide-accent" />
                  )}
                </button>

                {/* 확장된 커스텀 피커 */}
                {showCustomPicker && (
                  <div className="space-y-3 rounded-lg border border-panel-border/60 p-3 animate-fade-in" style={{ backgroundColor: 'var(--control-bg)' }}>
                    {/* Native Color Input */}
                    <div className="flex gap-2">
                      <input
                        ref={colorInputRef}
                        type="color"
                        value={customColor}
                        onChange={(e) => handleCustomColorChange(e.target.value)}
                        className="w-0 h-0 opacity-0 absolute"
                      />
                      <button
                        onClick={openNativeColorPicker}
                        className="flex-1 h-10 rounded-lg border border-dashed border-panel-border/60 hover:border-ide-accent transition-colors flex items-center justify-center gap-2 text-ide-muted hover:text-ide-text text-xs"
                      >
                        <Pipette size={14} />
                        <span>Color Picker</span>
                      </button>
                      <div
                        className="w-10 h-10 rounded-lg cursor-pointer hover:scale-105 transition-transform flex-shrink-0"
                        style={{
                          backgroundColor: customColor,
                          boxShadow: `0 4px 12px ${customColor}40, inset 0 0 0 1px rgba(255,255,255,0.1)`
                        }}
                        onClick={openNativeColorPicker}
                      />
                    </div>

                    {/* Hex Input */}
                    <div className="flex items-center gap-2">
                      <span className="text-[10px] text-ide-muted w-6 flex-shrink-0">HEX</span>
                      <input
                        type="text"
                        value={customColor}
                        onChange={(e) => {
                          let val = e.target.value
                          if (!val.startsWith('#')) val = '#' + val
                          if (/^#[0-9A-Fa-f]{0,6}$/.test(val)) {
                            setCustomColor(val)
                            if (/^#[0-9A-Fa-f]{6}$/.test(val)) {
                              handleCustomColorChange(val)
                            }
                          }
                        }}
                        onBlur={(e) => {
                          if (/^#[0-9A-Fa-f]{6}$/.test(e.target.value)) {
                            handleCustomColorChange(e.target.value)
                          }
                        }}
                        className="flex-1 min-w-0 rounded border border-panel-border/60 px-2 py-1 text-xs font-mono text-ide-text focus:outline-none focus:ring-1 focus:ring-ide-accent"
                        style={{ backgroundColor: 'var(--control-bg)' }}
                        placeholder="#3B82F6"
                        maxLength={7}
                      />
                    </div>

                    {/* 프리셋 스와치 - 빠른 Select */}
                    <div className="flex gap-1.5 flex-wrap">
                      {['#FF6B6B', '#4ECDC4', '#45B7D1', '#96CEB4', '#FFEAA7', '#DDA0DD', '#98D8C8', '#F7DC6F'].map(color => (
                        <button
                          key={color}
                          onClick={() => handleCustomColorChange(color)}
                          className={clsx(
                            'w-6 h-6 rounded-md transition-transform hover:scale-110',
                            customColor === color && 'ring-2 ring-offset-1 ring-offset-[var(--panel-bg-elevated)] ring-white/50'
                          )}
                          style={{ backgroundColor: color }}
                          title={color}
                        />
                      ))}
                    </div>
                  </div>
                )}
              </div>
            </div>

            {/* 푸터 힌트 (고정) */}
            <div className="flex-shrink-0 px-4 pb-4">
              <p className="pt-3 border-t border-panel-border/50 text-[10px] text-ide-muted text-center">
                Theme accent is applied across all UI elements
              </p>
            </div>
          </div>
        </>,
        document.body
      )}
    </div>
  )
}

export default memo(AccentColorPicker)
