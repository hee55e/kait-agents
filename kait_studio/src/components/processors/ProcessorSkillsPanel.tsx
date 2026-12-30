import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import clsx from 'clsx'
import { useTranslation } from '../../locales'
import { Loader2, RefreshCw } from 'lucide-react'

import type {
  AvailableSkillCatalogItem,
  AvailableSkillCatalogLimitation,
  AvailableSkillWorkDomainCatalogFacet,
} from '../../resources/skillDiscoveryResource'
import SkillBrowserModal from '../skills/SkillBrowserModal'
import SkillGlyph from '../skills/SkillGlyph'
import SkillStatusSwitch from '../skills/SkillStatusSwitch'
import {
  getSkillArgumentLabel,
  getSkillCategoryLabel,
  getSkillModeLabel,
  getSkillSourceVisual,
} from '../skills/skillPresentation'
import { getProcessorSkillProfile } from './processorEditorConfig'

interface ProcessorSkillsPanelProps {
  processorId?: string
  allowedTools?: string[]
  onManageTools?: () => void
  projectRoot?: string | null
  config: Record<string, unknown>
  skills: AvailableSkillCatalogItem[]
  workDomains: AvailableSkillWorkDomainCatalogFacet[] | null
  loading: boolean
  error?: string | null
  statusMessage?: string | null
  limitations: AvailableSkillCatalogLimitation[]
  pendingSkillName?: string | null
  pendingSkillNames?: string[]
  bulkPending?: boolean
  onToggleSkill: (skillName: string, enabled: boolean) => void
  onBulkToggleSkills?: (skillNames: string[], mode: 'enable' | 'disable' | 'replace') => void
  onRefresh?: () => void
}

interface ProcessorSkillRowProps {
  name: string
  displayName: string
  description: string
  sourceKind: AvailableSkillCatalogItem['sourceKind']
  mode?: AvailableSkillCatalogItem['mode']
  category?: string
  argumentLabel: string
  active: boolean
  pending: boolean
  disabled: boolean
  onToggleSkill: (skillName: string, enabled: boolean) => void
}

const SKILL_SIGNATURE_SEPARATOR = '\u001f'
const SKILL_ROW_SIGNATURE_SEPARATOR = '\u001e'
const DISABLED_SKILL_BINDING_SIGNATURE = '0'

function getProcessorSkillBindingSignature(config: Record<string, unknown>): string {
  const profile = getProcessorSkillProfile(config)
  if (profile.enabled !== true) return DISABLED_SKILL_BINDING_SIGNATURE
  return `1${SKILL_SIGNATURE_SEPARATOR}${(profile.allowed_skills || []).join(SKILL_SIGNATURE_SEPARATOR)}`
}

function getAllowedSkillNamesFromSignature(signature: string): string[] {
  if (!signature || signature === DISABLED_SKILL_BINDING_SIGNATURE) return []
  const [, ...names] = signature.split(SKILL_SIGNATURE_SEPARATOR)
  return names.filter(Boolean)
}

function getSkillRowsSignature(skills: AvailableSkillCatalogItem[]): string {
  return skills.map((skill) => [
    skill.sourceKind,
    skill.name,
    skill.displayName,
    skill.description,
    skill.mode || '',
    getSkillCategoryLabel(skill.category),
    getSkillArgumentLabel(skill),
  ].join(SKILL_SIGNATURE_SEPARATOR)).join(SKILL_ROW_SIGNATURE_SEPARATOR)
}

function getLimitationsSignature(limitations: AvailableSkillCatalogLimitation[]): string {
  return limitations.map((limitation) => `${limitation.code}${SKILL_SIGNATURE_SEPARATOR}${limitation.message}`).join(SKILL_ROW_SIGNATURE_SEPARATOR)
}

function areProcessorSkillRowPropsEqual(prev: ProcessorSkillRowProps, next: ProcessorSkillRowProps): boolean {
  return prev.name === next.name &&
    prev.displayName === next.displayName &&
    prev.description === next.description &&
    prev.sourceKind === next.sourceKind &&
    prev.mode === next.mode &&
    prev.category === next.category &&
    prev.argumentLabel === next.argumentLabel &&
    prev.active === next.active &&
    prev.pending === next.pending &&
    prev.disabled === next.disabled &&
    prev.onToggleSkill === next.onToggleSkill
}

const ProcessorSkillRow = memo(function ProcessorSkillRow({
  name,
  displayName,
  description,
  sourceKind,
  mode,
  category,
  argumentLabel,
  active,
  pending,
  disabled,
  onToggleSkill,
}: ProcessorSkillRowProps) {
  const { t } = useTranslation()
  const visual = getSkillSourceVisual(sourceKind)
  const handleToggle = useCallback(() => {
    onToggleSkill(name, !active)
  }, [active, name, onToggleSkill])

  return (
    <article
      className={clsx(
        'processor-skill-row flex items-start gap-3 px-3 py-3 transition-colors sm:px-3.5',
        active ? visual.rowClass : 'bg-transparent',
        '',
      )}
    >
      <div className={clsx(
        'processor-skill-row__glyph relative mt-0.5 grid h-10 w-10 shrink-0 place-items-center rounded-2xl border text-ide-muted',
        active ? 'border-ide-border/60 text-ide-accent' : 'border-ide-border/55',
      )}>
        <SkillGlyph size={22} active={active} quiet={!active} />
        {active && <span className="absolute -right-0.5 -top-0.5 h-2.5 w-2.5 rounded-full border-2 border-ide-bg bg-[color:var(--status-success-text)]" />}
      </div>

      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="truncate text-sm font-semibold text-ide-text">{displayName}</span>
          <span className={clsx('rounded-full px-2 py-0.5 text-[10px] font-bold ring-1', visual.chipClass)}>
            {visual.label}
          </span>
          <span className="rounded-full bg-ide-panel px-2 py-0.5 text-[10px] font-bold text-ide-muted ring-1">
            {getSkillModeLabel(mode)}
          </span>
          <span className="rounded-full bg-ide-bg px-2 py-0.5 text-[10px] font-bold text-ide-muted ring-1">
            {getSkillCategoryLabel(category)}
          </span>
        </div>
        <div className="mt-0.5 truncate font-mono text-[11px]">{name}</div>
        <p className="mt-1 line-clamp-2 max-w-[520px] text-xs leading-relaxed text-ide-muted">
          {description}
        </p>
        {argumentLabel && (
          <div className="mt-1.5 inline-flex max-w-full rounded-lg px-2 py-1 text-[11px] text-ide-muted ring-1">
            <span className="mr-1 font-semibold">{t('processorEditor.skills.arguments')}</span>
            <span className="truncate">{argumentLabel}</span>
          </div>
        )}
      </div>

      <SkillStatusSwitch
        checked={active}
        disabled={disabled}
        loading={pending}
        compact
        label={t(active ? 'processorEditor.skills.disable' : 'processorEditor.skills.enable', { name: displayName })}
        onClick={handleToggle}
      />
    </article>
  )
}, areProcessorSkillRowPropsEqual)

function ProcessorSkillLoadingPreview() {
  return (
    <div className="divide-y divide-ide-border/50">
      {Array.from({ length: 3 }).map((_, index) => (
        <div key={index} className="flex items-center gap-3 px-3.5 py-3">
          <div className="h-10 w-10 animate-pulse rounded-2xl" />
          <div className="min-w-0 flex-1 space-y-2">
            <div className="h-3 w-40 max-w-[58%] animate-pulse rounded-full" />
            <div className="h-2.5 w-64 max-w-[78%] animate-pulse rounded-full" />
          </div>
          <div className="h-7 w-[68px] animate-pulse rounded-full" />
        </div>
      ))}
    </div>
  )
}

function ProcessorSkillsPanel({
  processorId,
  allowedTools,
  onManageTools,
  projectRoot,
  config,
  skills,
  workDomains,
  loading,
  error,
  statusMessage,
  limitations,
  pendingSkillName,
  pendingSkillNames = [],
  bulkPending = false,
  onToggleSkill,
  onBulkToggleSkills,
  onRefresh,
}: ProcessorSkillsPanelProps) {
  const { t } = useTranslation()
  const [browserOpen, setBrowserOpen] = useState(false)
  const skillBindingSignature = getProcessorSkillBindingSignature(config)
  const activeSkillNames = useMemo(() => {
    const allowedNames = getAllowedSkillNamesFromSignature(skillBindingSignature)
    if (allowedNames.length === 0) return new Set<string>()

    const allowedNameSet = new Set(allowedNames)
    const activeNames = new Set<string>()
    for (const skill of skills) {
      if (allowedNameSet.has(skill.name)) {
        activeNames.add(skill.name)
      }
    }
    return activeNames
  }, [skillBindingSignature, skills])
  const activeCount = activeSkillNames.size
  const inactiveCount = Math.max(skills.length - activeCount, 0)
  const hasSkills = skills.length > 0
  const disabled = !processorId
  const onToggleSkillRef = useRef(onToggleSkill)
  useEffect(() => {
    onToggleSkillRef.current = onToggleSkill
  }, [onToggleSkill])

  const isSkillActive = useCallback((skillName: string) => activeSkillNames.has(skillName), [activeSkillNames])
  const handleToggleSkill = useCallback((skillName: string, enabled: boolean) => {
    onToggleSkillRef.current(skillName, enabled)
  }, [])
  const handleOpenBrowser = useCallback(() => setBrowserOpen(true), [])
  const handleCloseBrowser = useCallback(() => setBrowserOpen(false), [])

  return (
    <section className="processor-tonal-section processor-tonal-section--skills pt-6" aria-labelledby="processor-skills-heading">
      <div className="processor-tonal-section__header mb-3 flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 items-start gap-3">
          <div className="processor-tonal-section__hero-icon grid h-10 w-10 shrink-0 place-items-center rounded-2xl border border-ide-border/55 shadow-[inset_0_1px_0_rgba(255,255,255,0.035)]">
            <SkillGlyph size={22} active={activeCount > 0} />
          </div>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h4 id="processor-skills-heading" className="text-xs font-bold uppercase tracking-[0.14em] text-ide-text">
                {t('processorEditor.skills.title')}
              </h4>
              <span className="rounded-full bg-ide-panel px-2 py-0.5 text-[10px] font-bold text-ide-muted ring-1">
                {t('processorEditor.skills.activeCount', { active: activeCount, total: skills.length })}
              </span>
            </div>
            <p className="mt-1 max-w-[430px] text-[11px] leading-relaxed text-ide-muted">
              {t('processorEditor.skills.description')}
            </p>
          </div>
        </div>

        <div className="flex shrink-0 flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={handleOpenBrowser}
            className="inline-flex h-9 items-center gap-2 rounded-xl border border-ide-border bg-ide-panel px-3 text-[11px] font-bold text-ide-text transition-colors hover:bg-ide-hover focus:outline-none focus-visible:ring-1 focus-visible:ring-ide-accent/40"
          >
            <SkillGlyph size={15} active={activeCount > 0} />
            {t('processorEditor.skills.browser')}
          </button>
          {onRefresh && (
            <button
              type="button"
              onClick={onRefresh}
              disabled={loading}
              className="inline-flex h-9 items-center gap-2 rounded-xl border border-ide-border/80 bg-ide-bg px-3 text-[11px] font-bold text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:cursor-wait disabled:opacity-60 focus:outline-none focus-visible:ring-1 focus-visible:ring-ide-accent/40"
            >
              {loading ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />}
              {t('processorEditor.skills.sync')}
            </button>
          )}
        </div>
      </div>

      <div role="status" className="mb-3 px-1 py-2 text-xs text-ide-muted">
        <p>{t('nativeConnectors.skills.approvalNote')}</p>
        {allowedTools && !allowedTools.includes('invoke_skill') && (
          <p className="mt-1 text-[color:var(--status-warning-text)]">{t('nativeConnectors.skills.invocationMissing')}</p>
        )}
        {onManageTools && (
          <button type="button" onClick={onManageTools} className="mt-2 underline">
            {t('nativeConnectors.skills.manageToolBindings')}
          </button>
        )}
      </div>

      <div className="processor-tonal-card processor-tonal-card--skills overflow-hidden rounded-2xl border border-ide-border/50 shadow-[inset_0_1px_0_rgba(255,255,255,0.035)] isolate contain-paint">
        <div className="processor-skills-meter grid grid-cols-3 divide-x divide-ide-border/35 border-b">
          <div className="px-3.5 py-2.5">
            <div className="text-[10px] font-bold uppercase tracking-[0.16em] text-ide-muted">{t('processorEditor.skills.total')}</div>
            <div className="mt-1 text-lg font-bold tabular-nums text-ide-text">{skills.length}</div>
          </div>
          <div className="px-3.5 py-2.5">
            <div className="text-[10px] font-bold uppercase tracking-[0.16em] text-ide-muted">{t('processorEditor.skills.on')}</div>
            <div className="mt-1 text-lg font-bold tabular-nums text-[color:var(--status-success-text)]">{activeCount}</div>
          </div>
          <div className="px-3.5 py-2.5">
            <div className="text-[10px] font-bold uppercase tracking-[0.16em] text-ide-muted">{t('processorEditor.skills.off')}</div>
            <div className="mt-1 text-lg font-bold tabular-nums text-ide-muted">{inactiveCount}</div>
          </div>
        </div>

        {limitations.length > 0 && (
          <div className="m-3 rounded-xl border border-[color:var(--status-warning-border)] bg-[color:var(--status-warning-surface)] px-3 py-2 text-[11px] leading-relaxed text-[color:var(--status-warning-text)]">
            {limitations[0].message}
          </div>
        )}

        {!processorId && (
          <div className="m-3 rounded-xl border border-ide-border/70 px-3 py-2 text-[11px] leading-relaxed text-ide-muted">
            {t('processorEditor.skills.saveFirst')}
          </div>
        )}

        {error && (
          <div className="m-3 rounded-xl border border-[color:var(--status-danger-border)] bg-[color:var(--status-danger-surface)] px-3 py-2 text-[11px] leading-relaxed text-[color:var(--status-danger-text)]">
            {error}
          </div>
        )}

        {loading && !hasSkills ? (
          <ProcessorSkillLoadingPreview />
        ) : !hasSkills ? (
          <div className="flex min-h-[150px] flex-col items-center justify-center gap-3 px-6 py-7 text-center">
            <SkillGlyph size={34} quiet />
            <div className="text-sm font-semibold text-ide-text">{t('processorEditor.skills.emptyTitle')}</div>
            <p className="max-w-[320px] text-xs leading-relaxed text-ide-muted">
              {t('processorEditor.skills.emptyHint')}
            </p>
            {onRefresh && (
              <button
                type="button"
                onClick={onRefresh}
                disabled={loading}
                className="inline-flex items-center gap-2 rounded-xl border border-ide-border bg-ide-bg px-3 py-2 text-xs font-semibold text-ide-text transition-colors hover:bg-ide-hover disabled:opacity-60"
              >
                {loading ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />}
                {t('processorEditor.skills.syncCatalog')}
              </button>
            )}
          </div>
        ) : (
          <div className="processor-skills-list max-h-[286px] divide-y divide-ide-border/40 overflow-y-auto custom-scrollbar">
            {skills.map((skill) => {
              const active = activeSkillNames.has(skill.name)
              const pending = pendingSkillName === skill.name || pendingSkillNames.includes(skill.name)

              return (
                <ProcessorSkillRow
                  key={`${skill.sourceKind}:${skill.name}`}
                  name={skill.name}
                  displayName={skill.displayName}
                  description={skill.description}
                  sourceKind={skill.sourceKind}
                  mode={skill.mode}
                  category={skill.category}
                  argumentLabel={getSkillArgumentLabel(skill)}
                  active={active}
                  pending={pending}
                  disabled={disabled}
                  onToggleSkill={handleToggleSkill}
                />
              )
            })}
          </div>
        )}
      </div>

      {browserOpen && (
        <SkillBrowserModal
          open={browserOpen}
          processorId={processorId}
          projectRoot={projectRoot}
          skills={skills}
          workDomains={workDomains}
          loading={loading}
          error={error}
          limitations={limitations}
          pendingSkillName={pendingSkillName}
          pendingSkillNames={pendingSkillNames}
          bulkPending={bulkPending}
          isSkillActive={isSkillActive}
          onToggleSkill={handleToggleSkill}
          onBulkToggleSkills={onBulkToggleSkills}
          onRefresh={onRefresh}
          onClose={handleCloseBrowser}
        />
      )}
    </section>
  )
}

function areProcessorSkillsPanelPropsEqual(prev: ProcessorSkillsPanelProps, next: ProcessorSkillsPanelProps): boolean {
  return prev.processorId === next.processorId &&
    prev.allowedTools?.includes('invoke_skill') === next.allowedTools?.includes('invoke_skill') &&
    prev.onManageTools === next.onManageTools &&
    prev.projectRoot === next.projectRoot &&
    prev.loading === next.loading &&
    prev.error === next.error &&
    prev.statusMessage === next.statusMessage &&
    prev.pendingSkillName === next.pendingSkillName &&
    (prev.pendingSkillNames || []).join(SKILL_SIGNATURE_SEPARATOR) === (next.pendingSkillNames || []).join(SKILL_SIGNATURE_SEPARATOR) &&
    prev.bulkPending === next.bulkPending &&
    prev.onToggleSkill === next.onToggleSkill &&
    prev.onBulkToggleSkills === next.onBulkToggleSkills &&
    prev.onRefresh === next.onRefresh &&
    getProcessorSkillBindingSignature(prev.config) === getProcessorSkillBindingSignature(next.config) &&
    JSON.stringify(prev.workDomains) === JSON.stringify(next.workDomains) &&
    getSkillRowsSignature(prev.skills) === getSkillRowsSignature(next.skills) &&
    getLimitationsSignature(prev.limitations) === getLimitationsSignature(next.limitations)
}

export default memo(ProcessorSkillsPanel, areProcessorSkillsPanelPropsEqual)
