import { useState, useCallback, useEffect, useRef, memo, type HTMLAttributes } from 'react'
import clsx from 'clsx'
import { Check, ChevronDown } from 'lucide-react'
import { shallow } from 'zustand/shallow'

import useStore from '../../stores/useStore'
import type { TextureMode } from '../../theme/themeContract'
import { TEXTURE_CATALOG } from '../../theme/textureCatalog'
import { useTranslation } from '../../locales'

function TexturePicker({ className }: HTMLAttributes<HTMLDivElement>) {
  const { t } = useTranslation()
  const [isOpen, setIsOpen] = useState(false)
  const rootRef = useRef<HTMLDivElement | null>(null)

  const { texture, setTexture } = useStore((state) => ({
    texture: state.texture,
    setTexture: state.setTexture,
  }), shallow)

  const activeTexture = TEXTURE_CATALOG.find((option) => option.id === texture) ?? TEXTURE_CATALOG[0]

  const handleToggle = useCallback(() => {
    setIsOpen((prev) => !prev)
  }, [])

  const handleSelect = useCallback((textureId: TextureMode) => {
    setTexture(textureId)
    setIsOpen(false)
  }, [setTexture])

  useEffect(() => {
    if (!isOpen || !rootRef.current) return

    const frameId = window.requestAnimationFrame(() => {
      const root = rootRef.current
      if (!root) return
      const menu = root.closest('[data-header-menu-keepopen="true"]') as HTMLElement | null
      if (!menu) return

      const rootRect = root.getBoundingClientRect()
      const menuRect = menu.getBoundingClientRect()
      const overflowBelow = rootRect.bottom - menuRect.bottom
      if (overflowBelow > 0) {
        menu.scrollTop += overflowBelow + 12
      }
    })

    return () => window.cancelAnimationFrame(frameId)
  }, [isOpen])

  return (
    <div ref={rootRef} className={clsx('min-w-0', className)}>
      <button
        type="button"
        onClick={handleToggle}
        className={clsx(
          'header-more-item justify-between gap-2 px-2.5 py-1.5',
          isOpen && 'header-more-item-active'
        )}
        aria-expanded={isOpen}
        aria-label={t('userSettings.appearance.texture.title')}
      >
        <span className="flex min-w-0 items-center gap-2">
          <span
            className={clsx(
              'flex h-7 w-7 shrink-0 items-center justify-center rounded-md border',
              activeTexture.previewClass
            )}
          >
            <span className="text-[9px] font-bold opacity-70">{activeTexture.previewLabel}</span>
          </span>
          <span className="min-w-0 text-left">
            <span className="block truncate text-[11px] font-medium text-ide-text">
              {t('userSettings.appearance.texture.title')}
            </span>
            <span className="block truncate text-[10px] text-ide-muted">
              {t(activeTexture.titleKey)}
            </span>
          </span>
        </span>

        <ChevronDown
          size={13}
          className={clsx('shrink-0 text-ide-muted transition-transform', isOpen && 'rotate-180')}
        />
      </button>

      {isOpen ? (
        <div className="mt-1.5 w-full rounded-lg border border-panel-border/40 bg-transparent p-1 animate-fade-in-fast">
          <div className="grid grid-cols-2 gap-1">
            {TEXTURE_CATALOG.map((textureOption) => {
              const isSelected = activeTexture.id === textureOption.id
              return (
                <button
                  key={textureOption.id}
                  type="button"
                  onClick={() => handleSelect(textureOption.id)}
                  className={clsx(
                    'flex min-w-0 items-center gap-1.5 rounded-md px-1.5 py-1.5 text-left text-[10px] transition-colors',
                    isSelected
                      ? 'text-ide-accent'
                      : 'text-ide-muted hover:bg-ide-hover hover:text-ide-text'
                  )}
                  title={`${t(textureOption.titleKey)} - ${t(textureOption.descriptionKey)}`}
                >
                  <span
                    className={clsx(
                      'flex h-5 w-5 shrink-0 items-center justify-center rounded border text-[8px] font-bold uppercase opacity-90',
                      textureOption.previewClass
                    )}
                  >
                    {textureOption.previewLabel}
                  </span>
                  <span className="min-w-0 flex-1 truncate font-medium">
                    {t(textureOption.titleKey)}
                  </span>
                  {isSelected ? <Check size={11} className="shrink-0" /> : null}
                </button>
              )
            })}
          </div>
        </div>
      ) : null}
    </div>
  )
}

export default memo(TexturePicker)
