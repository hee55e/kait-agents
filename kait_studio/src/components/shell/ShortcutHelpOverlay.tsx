import { Keyboard, X } from 'lucide-react'
import { Fragment, useMemo } from 'react'
import { useTranslation } from '../../locales'
import { formatShortcutLabels, useKeyboardShortcut } from '../../hooks/useKeyboardShortcut'
import {
  SHORTCUT_GROUPS,
  STUDIO_SHORTCUTS,
  STUDIO_SHORTCUT_DEFINITIONS,
  type ShortcutDefinition,
} from '../../features/shortcuts/registry'
import { useOverlayDismissGuard } from '../ui/useOverlayDismissGuard'

interface ShortcutHelpOverlayProps {
  open: boolean
  onClose: () => void
}

function splitComboKeys(combo: string): string[] {
  const keys = combo.split('+').map((part) => part.trim()).filter(Boolean)
  return keys.length > 0 ? keys : [combo]
}

function KeyCombo({ label }: { label: string }) {
  const keys = splitComboKeys(label)
  return (
    <span className="kbd-combo">
      {keys.map((key, index) => (
        <Fragment key={`${key}-${index}`}>
          {index > 0 && <span className="kbd-combo-plus" aria-hidden="true">+</span>}
          <kbd className="kbd-cap">{key}</kbd>
        </Fragment>
      ))}
    </span>
  )
}

function ShortcutKeys({ shortcuts }: { shortcuts: ShortcutDefinition['shortcuts'] }) {
  return (
    <span className="shortcut-row-combos">
      {formatShortcutLabels(shortcuts)
        .split(' / ')
        .map((combo) => (
          <KeyCombo key={combo} label={combo} />
        ))}
    </span>
  )
}

function ShortcutRow({ definition }: { definition: ShortcutDefinition }) {
  const { t } = useTranslation()
  return (
    <div className="shortcut-row">
      <div className="min-w-0">
        <div className="shortcut-row-title">{t(definition.titleKey)}</div>
        <div className="shortcut-row-desc">{t(definition.descriptionKey)}</div>
      </div>
      <div className="shortcut-row-keys">
        <ShortcutKeys shortcuts={definition.shortcuts} />
        <div className="shortcut-row-scope">{t(definition.scopeKey)}</div>
      </div>
    </div>
  )
}

function ShellZone({
  definition,
  arrow,
  placement,
}: {
  definition: ShortcutDefinition
  arrow: string
  placement: 'top' | 'left' | 'right'
}) {
  const { t } = useTranslation()
  return (
    <div
      className={`shortcut-shell-zone shortcut-shell-zone--${placement}`}
      title={t(definition.descriptionKey)}
    >
      <kbd className="kbd-cap kbd-cap--arrow">{arrow}</kbd>
      <span className="shortcut-shell-zone-label">{t(definition.titleKey)}</span>
    </div>
  )
}

function ShellMap({ definitions }: { definitions: ShortcutDefinition[] }) {
  const { t } = useTranslation()
  const definitionById = useMemo(() => {
    const map = new Map<string, ShortcutDefinition>()
    definitions.forEach((definition) => map.set(definition.id, definition))
    return map
  }, [definitions])

  const left = definitionById.get('toggle-left-explorer')
  const right = definitionById.get('toggle-right-panel')
  const up = definitionById.get('toggle-top-chrome')

  return (
    <div className="shortcut-shell-map" role="img" aria-label={t('app.shortcuts.spatial.mapTitle')}>
      {up && <ShellZone definition={up} arrow="↑" placement="top" />}
      {left && <ShellZone definition={left} arrow="←" placement="left" />}
      <div className="shortcut-shell-canvas">
        <p>{t('app.shortcuts.scopeSummary')}</p>
      </div>
      {right && <ShellZone definition={right} arrow="→" placement="right" />}
      <div
        className="shortcut-shell-zone shortcut-shell-zone--bottom shortcut-shell-zone--reserved"
        title={t('app.shortcuts.spatial.down.description')}
      >
        <kbd className="kbd-cap kbd-cap--arrow kbd-cap--muted">↓</kbd>
        <span className="shortcut-shell-zone-label">{t('app.shortcuts.spatial.down.title')}</span>
      </div>
    </div>
  )
}

export default function ShortcutHelpOverlay({ open, onClose }: ShortcutHelpOverlayProps) {
  const { t } = useTranslation()
  const overlayDismiss = useOverlayDismissGuard(onClose, { enabled: open })

  useKeyboardShortcut({
    shortcut: STUDIO_SHORTCUTS.CLOSE_OVERLAY,
    onTrigger: () => onClose(),
    enabled: open,
    target: typeof document !== 'undefined' ? document : null,
    preventDefault: true,
    stopPropagation: true,
    capture: true,
  })

  const groupedDefinitions = useMemo(() => {
    const groups = new Map<string, ShortcutDefinition[]>()
    for (const definition of STUDIO_SHORTCUT_DEFINITIONS) {
      const current = groups.get(definition.group) || []
      current.push(definition)
      groups.set(definition.group, current)
    }
    return groups
  }, [])

  const spatialDefinitions = groupedDefinitions.get('spatial') || []
  const spatialGroup = SHORTCUT_GROUPS.find((group) => group.id === 'spatial')

  if (!open) return null

  return (
    <div
      className="fixed inset-0 z-[10020] flex items-center justify-center p-4"
      onPointerDownCapture={overlayDismiss.onRootPointerDownCapture}
      onPointerDown={overlayDismiss.onOverlayPointerDown}
      onClick={overlayDismiss.onOverlayClick}
    >
      <div className="absolute inset-0 bg-black/70 backdrop-blur-sm" />
      <div className="shortcut-help-panel relative z-10 w-full max-w-3xl overflow-hidden rounded-3xl bg-ide-bg">
        <div className="flex items-start justify-between gap-4 px-7 pt-6">
          <div className="flex min-w-0 items-start gap-3">
            <span className="shortcut-help-glyph mt-0.5">
              <Keyboard size={17} />
            </span>
            <div className="min-w-0">
              <h2 className="text-lg font-semibold leading-tight text-ide-text">{t('app.shortcuts.title')}</h2>
              <p className="mt-1 text-[13px] leading-5">{t('app.shortcuts.description')}</p>
            </div>
          </div>
          <div className="flex shrink-0 items-center gap-3">
            <ShortcutKeys shortcuts={STUDIO_SHORTCUTS.OPEN_SHORTCUT_HELP} />
            <button
              type="button"
              onClick={onClose}
              className="btn-icon"
              aria-label={t('app.shortcuts.close')}
              title={t('app.shortcuts.close')}
            >
              <X size={18} />
            </button>
          </div>
        </div>

        <div className="max-h-[76vh] overflow-y-auto px-7 pb-7 pt-6">
          <section className="shortcut-section" style={{ marginTop: 0 }}>
            {spatialGroup && (
              <>
                <h3 className="shortcut-section-title">{t(spatialGroup.titleKey)}</h3>
                <p className="shortcut-section-desc">{t('app.shortcuts.spatial.description')}</p>
              </>
            )}
            <div className="mt-3">
              <ShellMap definitions={spatialDefinitions} />
            </div>
          </section>

          {SHORTCUT_GROUPS.filter((group) => group.id !== 'spatial').map((group) => {
            const definitions = groupedDefinitions.get(group.id) || []
            if (definitions.length === 0) return null

            return (
              <section key={group.id} className="shortcut-section">
                <h3 className="shortcut-section-title">{t(group.titleKey)}</h3>
                <p className="shortcut-section-desc">{t(group.descriptionKey)}</p>
                <div className="shortcut-rows">
                  {definitions.map((definition) => (
                    <ShortcutRow key={definition.id} definition={definition} />
                  ))}
                </div>
              </section>
            )
          })}
        </div>
      </div>
    </div>
  )
}
