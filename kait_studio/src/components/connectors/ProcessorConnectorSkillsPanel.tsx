import { useMemo } from 'react'
import { AlertTriangle, Loader2, PackageOpen, RefreshCw } from 'lucide-react'

import { useTranslation } from '../../locales'
import type { AvailableSkillCatalogItem } from '../../resources/skillDiscoveryResource'
import SkillGlyph from '../skills/SkillGlyph'
import SkillStatusSwitch from '../skills/SkillStatusSwitch'
import {
  getSkillCategoryLabel,
  getSkillModeLabel,
  getSkillSourceVisual,
} from '../skills/skillPresentation'
import { useProcessorSkillBindingController } from '../processors/useProcessorSkillBindingController'
import {
  readConnectorSkillSurface,
  type ConnectorSkillAssociation,
  type ConnectorSkillRelationship,
} from './shared/connectorSkillSurface'

const RELATIONSHIP_KEYS: Record<ConnectorSkillRelationship, string> = {
  recommended: 'connectorDetails.skills.relationship.recommended',
  companion: 'connectorDetails.skills.relationship.companion',
  provider_pack: 'connectorDetails.skills.relationship.providerPack',
}

interface ProcessorConnectorSkillsPanelProps {
  processorId: string
  metadata: unknown
}

export default function ProcessorConnectorSkillsPanel({
  processorId,
  metadata,
}: ProcessorConnectorSkillsPanelProps) {
  const { t } = useTranslation()
  const parsed = useMemo(() => readConnectorSkillSurface(metadata), [metadata])
  const surface = parsed.surface
  const binding = useProcessorSkillBindingController(processorId)
  const catalogByName = useMemo(() => new Map(
    binding.skills.map((skill) => [skill.name, skill] as const),
  ), [binding.skills])
  const associationNames = useMemo(
    () => surface?.associations.map((association) => association.skill) || [],
    [surface],
  )
  const activeCount = associationNames.reduce(
    (count, skillName) => count + (binding.isSkillActive(skillName) ? 1 : 0),
    0,
  )
  const allAvailableAssociationNames = associationNames.filter((skillName) => catalogByName.has(skillName))
  const activeAssociationNames = associationNames.filter(binding.isSkillActive)
  const allAvailableActive = allAvailableAssociationNames.length > 0
    && allAvailableAssociationNames.every(binding.isSkillActive)
  const shouldDisableAssociations = activeAssociationNames.length > 0
    && (allAvailableAssociationNames.length === 0 || allAvailableActive)
  const bulkAssociationNames = shouldDisableAssociations
    ? associationNames
    : allAvailableAssociationNames

  if (parsed.state === 'invalid') {
    return (
      <div className="connector-bind-skills-state connector-bind-skills-state--warning">
        <AlertTriangle size={22} />
        <div>
          <h3>{t('connectors.binding.skillsInvalidTitle')}</h3>
          <p>{t('connectors.binding.skillsInvalidDescription')}</p>
        </div>
      </div>
    )
  }

  if (parsed.state === 'absent' || !surface || surface.associations.length === 0) {
    return (
      <div className="connector-bind-skills-state">
        <SkillGlyph size={26} quiet />
        <div>
          <h3>{t('connectors.binding.skillsEmptyTitle')}</h3>
          <p>{t('connectors.binding.skillsEmptyDescription')}</p>
        </div>
      </div>
    )
  }

  const pendingNameSet = new Set(binding.pendingSkillNames)
  const bulkBusy = binding.bulkPending || binding.pendingSkillName !== null

  return (
    <div className="connector-bind-skills scrollbar-thin">
      <div className="connector-bind-skills-intro">
        <SkillGlyph size={22} active={activeCount > 0} />
        <div>
          <h3>{t('connectors.binding.skillsTitle')}</h3>
          <p>{surface.summary || t('connectors.binding.skillsDescription')}</p>
          <span>{t('connectors.binding.skillsImmediateNote')}</span>
          <p>{t('nativeConnectors.skills.approvalNote')}</p>
        </div>
        <div className="connector-bind-skills-intro-actions">
          <span className="connector-bind-skills-count">
            {t('connectors.binding.skillsActiveOf', { active: activeCount, total: associationNames.length })}
          </span>
          {bulkAssociationNames.length > 0 && (
            <button
              type="button"
              className="connector-bind-detail-recommended-btn"
              disabled={bulkBusy}
              onClick={() => void binding.toggleSkillsBulk(
                bulkAssociationNames,
                shouldDisableAssociations ? 'disable' : 'enable',
              )}
            >
              {binding.bulkPending ? <Loader2 size={12} className="animate-spin" /> : null}
              {shouldDisableAssociations
                ? t('connectors.binding.skillsDisableAll')
                : t('connectors.binding.skillsEnableAll')}
            </button>
          )}
          <button
            type="button"
            className="connector-bind-skills-refresh"
            disabled={binding.loading}
            onClick={binding.refresh}
            aria-label={t('connectors.binding.skillsRefresh')}
            title={t('connectors.binding.skillsRefresh')}
          >
            {binding.loading ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />}
          </button>
        </div>
      </div>

      {binding.statusMessage && (
        <div className="connector-bind-skills-notice">
          <RefreshCw size={13} className="animate-spin" />
          {binding.statusMessage}
        </div>
      )}
      {binding.limitations.length > 0 && (
        <div className="connector-bind-skills-notice connector-bind-skills-notice--warning">
          <AlertTriangle size={13} />
          {binding.limitations[0].message}
        </div>
      )}
      {binding.error && (
        <div className="connector-bind-skills-notice connector-bind-skills-notice--error">
          <AlertTriangle size={13} />
          {binding.error}
        </div>
      )}

      {binding.loading && binding.skills.length === 0 ? (
        <div className="connector-bind-skills-loading" role="status">
          <Loader2 size={22} className="animate-spin" />
          <span>{t('connectors.binding.skillsLoading')}</span>
        </div>
      ) : (
        <div className="connector-bind-skills-list">
          {surface.associations.map((association) => {
            const skill = catalogByName.get(association.skill)
            const active = binding.isSkillActive(association.skill)
            const pending = binding.pendingSkillName === association.skill || pendingNameSet.has(association.skill)
            return (
              <ConnectorSkillBindingRow
                key={association.skill}
                association={association}
                skill={skill}
                active={active}
                pending={pending}
                disabled={(!skill && !active) || binding.bulkPending}
                onToggle={(enabled) => void binding.toggleSkill(association.skill, enabled)}
                t={t}
              />
            )
          })}
          {surface.packs.map((pack, index) => (
            <div key={`${pack.label}-${index}`} className="connector-bind-skill-row connector-bind-skill-row--pack">
              <div className="connector-bind-skill-row-icon"><PackageOpen size={20} /></div>
              <div className="connector-bind-skill-row-content">
                <div className="connector-bind-skill-row-title-line">
                  <h3>{pack.label}</h3>
                  <span className="connector-skill-status">
                    {t('connectorDetails.skills.relationship.providerPack')}
                  </span>
                </div>
                <p>{pack.description}</p>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

function ConnectorSkillBindingRow({
  association,
  skill,
  active,
  pending,
  disabled,
  onToggle,
  t,
}: {
  association: ConnectorSkillAssociation
  skill?: AvailableSkillCatalogItem
  active: boolean
  pending: boolean
  disabled: boolean
  onToggle: (enabled: boolean) => void
  t: ReturnType<typeof useTranslation>['t']
}) {
  const sourceVisual = skill ? getSkillSourceVisual(skill.sourceKind) : null
  const description = skill?.description || association.description || t('connectorDetails.skills.noDescription')
  const displayName = skill?.displayName || association.skill

  return (
    <article className={`connector-bind-skill-row${skill ? '' : ' connector-bind-skill-row--unavailable'}${active ? ' connector-bind-skill-row--active' : ''}`}>
      <div className="connector-bind-skill-row-icon">
        <SkillGlyph size={21} active={active} quiet={!active} />
      </div>
      <div className="connector-bind-skill-row-content">
        <div className="connector-bind-skill-row-title-line">
          <div className="min-w-0">
            <h3>{displayName}</h3>
            <code>{association.skill}</code>
          </div>
          <SkillStatusSwitch
            checked={active}
            disabled={disabled}
            loading={pending}
            compact
            label={t(
              active ? 'connectors.binding.skillsDisable' : 'connectors.binding.skillsEnable',
              { name: displayName },
            )}
            onClick={() => onToggle(!active)}
          />
        </div>
        <p>{description}</p>
        <div className="connector-bind-skill-row-meta">
          <span>{t(RELATIONSHIP_KEYS[association.relationship] as any)}</span>
          {sourceVisual && <span>{sourceVisual.label}</span>}
          {skill?.mode && <span>{getSkillModeLabel(skill.mode)}</span>}
          {skill?.category && <span>{getSkillCategoryLabel(skill.category)}</span>}
          {!skill && <span>{t('connectorDetails.skills.notInstalled')}</span>}
        </div>
      </div>
    </article>
  )
}
