import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { AlertCircle, Check, Loader2, ShieldCheck, X } from 'lucide-react'
import clsx from 'clsx'

import type { ToolAuthorizationEffect, ToolAuthorizationRule } from '../../api/executorConfig.contract'
import type { SessionToolAuthorizationEffectiveResponse } from '../../api/sessionToolAuthorization.contract'
import { useTranslation, type TranslationKey, type UseTranslationReturn } from '../../locales'
import { sessionToolAuthorizationResource } from '../../resources/sessionToolAuthorization'
import { authorizationRuleIdentity } from '../connectors/shared/toolAuthorizationModel'
import { useSessionToolAuthorizationController } from './useSessionToolAuthorizationController'

export interface ToolPolicyTarget {
  sessionId?: string | null
  toolName?: string | null
  action?: string | null
  connectorInstanceId?: string | null
}

interface ToolPolicyTriggerProps extends ToolPolicyTarget {
  children: ReactNode
  label?: string
  className?: string
}

type PolicyChoice = ToolAuthorizationEffect | 'inherit'
type Translate = UseTranslationReturn['t']

// Effect names reuse the Owner authorization editor vocabulary so the chat
// popup and the connector settings say the same thing.
const EFFECT_LABEL_KEYS: Record<ToolAuthorizationEffect, TranslationKey> = {
  allow: 'connectorDetails.authorization.effects.allow',
  ask: 'connectorDetails.authorization.effects.ask',
  deny: 'connectorDetails.authorization.effects.deny',
}

const POLICY_CHOICES: Array<{ value: PolicyChoice; labelKey: TranslationKey; helperKey: TranslationKey }> = [
  { value: 'inherit', labelKey: 'chat.toolPolicy.inherit', helperKey: 'chat.toolPolicy.choiceHelp.inherit' },
  { value: 'allow', labelKey: EFFECT_LABEL_KEYS.allow, helperKey: 'chat.toolPolicy.choiceHelp.allow' },
  { value: 'ask', labelKey: EFFECT_LABEL_KEYS.ask, helperKey: 'chat.toolPolicy.choiceHelp.ask' },
  { value: 'deny', labelKey: EFFECT_LABEL_KEYS.deny, helperKey: 'chat.toolPolicy.choiceHelp.deny' },
]

function effectLabel(effect: string, t: Translate): string {
  const key = EFFECT_LABEL_KEYS[effect as ToolAuthorizationEffect]
  return key ? t(key) : effect
}

function normalizeText(value: string | null | undefined): string {
  return typeof value === 'string' ? value.trim().toLowerCase() : ''
}

function isUuid(value: string | null | undefined): value is string {
  return typeof value === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(value.trim())
}

function targetRule(toolName: string, action: string, connectorInstanceId: string): ToolAuthorizationRule {
  return {
    ...(connectorInstanceId ? { connector_instance_id: connectorInstanceId } : {}),
    tool_name: toolName,
    ...(action ? { action } : {}),
    effect: 'ask',
  }
}

function exactRuleForTarget(
  rules: ToolAuthorizationRule[],
  toolName: string,
  action: string,
  connectorInstanceId: string,
): ToolAuthorizationRule | null {
  const identity = authorizationRuleIdentity(targetRule(toolName, action, connectorInstanceId))
  return rules.find((rule) => authorizationRuleIdentity(rule) === identity) || null
}

function policyStateLabel(
  choice: PolicyChoice,
  effective: SessionToolAuthorizationEffectiveResponse | null,
  t: Translate,
): string {
  if (!effective) return choice === 'inherit' ? t('chat.toolPolicy.status.inherited') : effectLabel(choice, t)
  // The saved session rule is not always the decision: a stricter rule on an
  // equivalent name (ai_network action <-> primitive tool) or an ancestor session
  // can still tighten it. Show the effective decision whenever it differs.
  const effectiveLabel = effectLabel(effective.effect, t)
  const state = choice === 'inherit'
    ? t('chat.toolPolicy.status.inheritedEffective', { effective: effectiveLabel })
    : effective.effect === choice
      ? effectLabel(choice, t)
      : t('chat.toolPolicy.status.overridden', { choice: effectLabel(choice, t), effective: effectiveLabel })
  const equivalent = effective.equivalent_target
  if (!equivalent) return state
  const target = equivalent.action ? `${equivalent.tool_name} · ${equivalent.action}` : equivalent.tool_name
  return t('chat.toolPolicy.status.equivalent', {
    state,
    reason: t('connectorDetails.authorization.preview.equivalentTarget'),
    target,
  })
}

export function ToolPolicyTrigger({
  sessionId: rawSessionId,
  toolName: rawToolName,
  action: rawAction,
  connectorInstanceId: rawConnectorInstanceId,
  children,
  label,
  className,
}: ToolPolicyTriggerProps) {
  const { t } = useTranslation()
  const sessionId = typeof rawSessionId === 'string' ? rawSessionId.trim() : ''
  const toolName = normalizeText(rawToolName)
  const action = normalizeText(rawAction)
  const connectorInstanceId = isUuid(rawConnectorInstanceId) ? rawConnectorInstanceId.trim().toLowerCase() : ''
  const disabled = !sessionId || !toolName
  const dialogId = useId()
  const triggerRef = useRef<HTMLButtonElement>(null)
  const dialogRef = useRef<HTMLDivElement>(null)
  const [open, setOpen] = useState(false)
  const [effective, setEffective] = useState<SessionToolAuthorizationEffectiveResponse | null>(null)
  const [effectiveLoading, setEffectiveLoading] = useState(false)
  const [effectiveError, setEffectiveError] = useState(false)
  const [position, setPosition] = useState({ top: 0, left: 0, ready: false })
  const controller = useSessionToolAuthorizationController({
    sessionId,
    resource: sessionToolAuthorizationResource,
  })
  const openController = controller.open
  const previewEffective = controller.previewEffective

  const currentRule = useMemo(
    () => exactRuleForTarget(controller.rules, toolName, action, connectorInstanceId),
    [action, connectorInstanceId, controller.rules, toolName],
  )
  const choice: PolicyChoice = currentRule?.effect || 'inherit'
  const scopeLabel = action ? `${toolName} · ${action}` : toolName

  const effectiveRequest = useMemo(() => ({
    ...(connectorInstanceId ? { connector_instance_id: connectorInstanceId } : {}),
    tool_name: toolName,
    ...(action ? { action } : {}),
  }), [action, connectorInstanceId, toolName])

  const refreshEffective = useCallback(async () => {
    setEffectiveLoading(true)
    setEffectiveError(false)
    try {
      setEffective(await previewEffective(effectiveRequest, { force: true }))
    } catch (error) {
      console.error('[ToolPolicyTrigger] Failed to refresh effective session policy:', error)
      setEffectiveError(true)
    } finally {
      setEffectiveLoading(false)
    }
  }, [effectiveRequest, previewEffective])

  const updatePosition = useCallback(() => {
    const trigger = triggerRef.current
    const dialog = dialogRef.current
    if (!trigger || !dialog) return
    const triggerRect = trigger.getBoundingClientRect()
    const dialogRect = dialog.getBoundingClientRect()
    const margin = 8
    const viewportWidth = window.innerWidth
    const viewportHeight = window.innerHeight
    const left = Math.min(
      Math.max(margin, triggerRect.left),
      Math.max(margin, viewportWidth - dialogRect.width - margin),
    )
    const below = triggerRect.bottom + 6
    const above = triggerRect.top - dialogRect.height - 6
    const top = below + dialogRect.height <= viewportHeight - margin || above < margin ? below : above
    setPosition({ top: Math.max(margin, top), left, ready: true })
  }, [])

  const close = useCallback((restoreFocus = true) => {
    setOpen(false)
    if (restoreFocus) triggerRef.current?.focus()
  }, [])

  useEffect(() => {
    if (!open) return
    openController()
    const abortController = new AbortController()
    setEffectiveLoading(true)
    setEffectiveError(false)
    previewEffective(effectiveRequest, { signal: abortController.signal })
      .then(setEffective)
      .catch((error) => {
        if (abortController.signal.aborted) return
        console.error('[ToolPolicyTrigger] Failed to load effective session policy:', error)
        setEffectiveError(true)
      })
      .finally(() => {
        if (!abortController.signal.aborted) setEffectiveLoading(false)
      })
    return () => abortController.abort()
  }, [effectiveRequest, open, openController, previewEffective])

  useLayoutEffect(() => {
    if (!open) return
    updatePosition()
    const onViewportChange = () => updatePosition()
    window.addEventListener('resize', onViewportChange)
    window.addEventListener('scroll', onViewportChange, true)
    return () => {
      window.removeEventListener('resize', onViewportChange)
      window.removeEventListener('scroll', onViewportChange, true)
    }
  }, [controller.loading, open, updatePosition])

  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null
      if (dialogRef.current?.contains(target) || triggerRef.current?.contains(target)) return
      close(false)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        close()
        return
      }
      if (event.key !== 'Tab' || !dialogRef.current) return
      const focusable = Array.from(dialogRef.current.querySelectorAll<HTMLElement>('button:not(:disabled), [href], [tabindex]:not([tabindex="-1"])'))
      if (focusable.length === 0) return
      const first = focusable[0]
      const last = focusable[focusable.length - 1]
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault()
        last.focus()
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault()
        first.focus()
      }
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    window.requestAnimationFrame(() => dialogRef.current?.querySelector<HTMLElement>('button:not(:disabled)')?.focus())
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [close, open])

  const choosePolicy = async (nextChoice: PolicyChoice) => {
    if (!controller.document || controller.saving) return
    const identity = authorizationRuleIdentity(targetRule(toolName, action, connectorInstanceId))
    const nextRules = controller.rules.filter((rule) => authorizationRuleIdentity(rule) !== identity)
    if (nextChoice !== 'inherit') {
      nextRules.push({
        ...(connectorInstanceId ? { connector_instance_id: connectorInstanceId } : {}),
        tool_name: toolName,
        ...(action ? { action } : {}),
        effect: nextChoice,
      })
    }
    const saved = await controller.saveRules(nextRules)
    if (!saved) return
    try {
      setEffective(await previewEffective(effectiveRequest, { force: true }))
      setEffectiveError(false)
    } catch (error) {
      console.error('[ToolPolicyTrigger] Failed to refresh effective session policy:', error)
      setEffectiveError(true)
    }
  }

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={clsx('inline-flex shrink-0 items-center justify-center border-0 bg-transparent p-0 text-inherit', disabled ? 'cursor-default' : 'cursor-pointer', className)}
        aria-label={label || (disabled ? t('chat.toolPolicy.unavailable') : t('chat.toolPolicy.openFor', { scope: scopeLabel }))}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? dialogId : undefined}
        disabled={disabled}
        onClick={(event) => {
          event.stopPropagation()
          if (disabled) return
          setOpen((value) => !value)
        }}
      >
        {children}
      </button>

      {open && typeof document !== 'undefined' ? createPortal(
        <div
          ref={dialogRef}
          id={dialogId}
          role="dialog"
          aria-modal="false"
          aria-label={t('chat.toolPolicy.dialogFor', { scope: scopeLabel })}
          className="fixed z-[1200] w-[min(19rem,calc(100vw-1rem))] rounded-xl bg-[var(--surface-control)] p-2.5 text-[var(--on-surface-control)] shadow-[0_16px_42px_rgba(0,0,0,0.28)] ring-1 ring-inset ring-[var(--edge-control-inset)]"
          style={{ top: position.top, left: position.left, visibility: position.ready ? 'visible' : 'hidden' }}
          onClick={(event) => event.stopPropagation()}
        >
          <div className="flex min-w-0 items-start gap-2">
            <span className="mt-0.5 inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-lg bg-[var(--accent-palette-tag-bg)] text-[var(--accent-palette-tag-fg)]">
              <ShieldCheck size={13} />
            </span>
            <div className="min-w-0 flex-1">
              <div className="text-[11px] font-semibold">{t('chat.toolPolicy.title')}</div>
              <div className="mt-0.5 break-words font-mono text-[10px] text-[var(--on-surface-control-muted)]">{scopeLabel}</div>
            </div>
            <button type="button" onClick={() => close()} className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-[var(--on-surface-control-muted)] hover:bg-[var(--surface-control-hover)] hover:text-[var(--on-surface-control)]" aria-label={t('chat.toolPolicy.close')}>
              <X size={12} />
            </button>
          </div>

          <div className="mt-2 grid grid-cols-2 gap-1" aria-label={t('chat.toolPolicy.choicesLabel')}>
            {POLICY_CHOICES.map((option) => {
              const selected = choice === option.value
              return (
                <button
                  key={option.value}
                  type="button"
                  disabled={controller.loading || controller.saving || !controller.document}
                  aria-pressed={selected}
                  onClick={() => void choosePolicy(option.value)}
                  className={clsx(
                    'min-w-0 rounded-lg px-2 py-1.5 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--edge-focus)]',
                    selected
                      ? 'bg-[var(--accent-palette-tag-bg)] text-[var(--accent-palette-tag-fg)] ring-1 ring-inset ring-[var(--accent-palette-tag-border)]'
                      : 'bg-[var(--surface-control-inset)] text-[var(--on-surface-control)] hover:bg-[var(--surface-control-hover)]',
                    (controller.loading || controller.saving || !controller.document) && 'opacity-60',
                  )}
                >
                  <span className="flex items-center gap-1 text-[10.5px] font-medium">
                    {selected ? <Check size={10} /> : null}
                    <span className="truncate">{t(option.labelKey)}</span>
                  </span>
                  <span className="mt-0.5 block text-[9.5px] leading-3.5 text-[var(--on-surface-control-muted)]">{t(option.helperKey)}</span>
                </button>
              )
            })}
          </div>

          <div className="mt-2 flex min-w-0 items-start gap-1.5 text-[9.5px] text-[var(--on-surface-control-muted)]">
            {(controller.loading || effectiveLoading || controller.saving) ? <Loader2 size={10} className="shrink-0 animate-spin" /> : controller.error || effectiveError ? <AlertCircle size={10} className="shrink-0 text-[var(--status-danger-text)]" /> : <ShieldCheck size={10} className="shrink-0" />}
            <span
              className="min-w-0 flex-1 break-words"
              title={effective?.equivalent_target ? t('connectorDetails.authorization.preview.equivalentHint') : undefined}
            >
              {controller.error
                ? controller.error
                : effectiveError
                  ? t('chat.toolPolicy.status.refreshFailed')
                  : controller.loading
                    ? t('chat.toolPolicy.status.loading')
                    : controller.saving
                      ? t('chat.toolPolicy.status.saving')
                      : effectiveLoading
                        ? t('chat.toolPolicy.status.resolving')
                        : t('chat.toolPolicy.status.state', { state: policyStateLabel(choice, effective, t) })}
            </span>
            {controller.error ? (
              <button
                type="button"
                disabled={controller.loading}
                onClick={() => void controller.reload()}
                className="shrink-0 rounded-md px-1.5 py-0.5 font-medium text-[var(--accent-palette-tag-fg)] hover:bg-[var(--surface-control-hover)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--edge-focus)]"
              >
                {controller.staleConflict ? t('chat.toolPolicy.reload') : t('chat.toolPolicy.retry')}
              </button>
            ) : effectiveError ? (
              <button
                type="button"
                disabled={effectiveLoading}
                onClick={() => void refreshEffective()}
                className="shrink-0 rounded-md px-1.5 py-0.5 font-medium text-[var(--accent-palette-tag-fg)] hover:bg-[var(--surface-control-hover)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--edge-focus)]"
              >
                {t('chat.toolPolicy.retry')}
              </button>
            ) : null}
          </div>
          <p className="mt-1.5 text-[9.5px] leading-3.5 text-[var(--on-surface-control-muted)]">
            {t('chat.toolPolicy.footnote')}
          </p>
        </div>,
        document.body,
      ) : null}
    </>
  )
}
