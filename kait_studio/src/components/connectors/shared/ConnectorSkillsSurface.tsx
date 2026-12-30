import { useEffect, useMemo, useState } from 'react'
import { AlertTriangle, ExternalLink, PackageOpen, RefreshCw } from 'lucide-react'

import SkillGlyph from '../../skills/SkillGlyph'
import { getSkillCategoryLabel, getSkillModeLabel, getSkillSourceVisual } from '../../skills/skillPresentation'
import {
  loadAvailableSkillsCached,
  type AvailableSkillCatalogItem,
  type AvailableSkillCatalogResource,
} from '../../../resources/skillDiscoveryResource'
import { useTranslation } from '../../../locales'
import {
  readConnectorSkillSurface,
  type ConnectorSkillAssociation,
  type ConnectorSkillRelationship,
} from './connectorSkillSurface'

const RELATIONSHIP_KEYS: Record<ConnectorSkillRelationship, string> = {
  recommended: 'connectorDetails.skills.relationship.recommended',
  companion: 'connectorDetails.skills.relationship.companion',
  provider_pack: 'connectorDetails.skills.relationship.providerPack',
}

interface ConnectorSkillsSurfaceProps {
  metadata: Record<string, unknown>
}

export function ConnectorSkillsSurface({ metadata }: ConnectorSkillsSurfaceProps) {
  const { t } = useTranslation()
  const parsed = useMemo(() => readConnectorSkillSurface(metadata), [metadata])
  const surface = parsed.surface
  const [catalog, setCatalog] = useState<AvailableSkillCatalogResource | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [requestVersion, setRequestVersion] = useState(0)

  useEffect(() => {
    if (parsed.state !== 'valid' || !surface || surface.associations.length === 0) return
    let disposed = false
    setLoading(true)
    setError(null)
    void loadAvailableSkillsCached({ force: requestVersion > 0 })
      .then(async (nextCatalog) => {
        if (disposed) return
        setCatalog(nextCatalog)
        if (nextCatalog.stale && nextCatalog.revalidating) {
          try {
            const freshCatalog = await loadAvailableSkillsCached({ force: true })
            if (!disposed) setCatalog(freshCatalog)
          } catch (nextError) {
            if (!disposed) setError(nextError)
          }
        }
      })
      .catch((nextError) => {
        if (!disposed) setError(nextError)
      })
      .finally(() => {
        if (!disposed) setLoading(false)
      })
    return () => {
      disposed = true
    }
  }, [parsed.state, requestVersion, surface])

  const catalogByName = useMemo(() => new Map(
    (catalog?.skills || []).map((skill) => [skill.name, skill] as const),
  ), [catalog])

  if (parsed.state === 'invalid') {
    return (
      <div className="connector-skills-state connector-skills-state--warning">
        <AlertTriangle size={22} />
        <div>
          <h3>{t('connectorDetails.skills.invalidTitle')}</h3>
          <p>{t('connectorDetails.skills.invalidDescription')}</p>
        </div>
      </div>
    )
  }

  if (parsed.state === 'absent' || !surface || (surface.associations.length === 0 && surface.packs.length === 0)) {
    return (
      <div className="connector-skills-state">
        <SkillGlyph size={26} quiet />
        <div>
          <h3>{t('connectorDetails.skills.emptyTitle')}</h3>
          <p>{t('connectorDetails.skills.emptyDescription')}</p>
        </div>
      </div>
    )
  }

  if (error && !catalog) {
    return (
      <div className="connector-skills-state connector-skills-state--warning">
        <AlertTriangle size={22} />
        <div>
          <h3>{t('connectorDetails.skills.loadFailedTitle')}</h3>
          <p>{t('connectorDetails.skills.loadFailedDescription')}</p>
          <button type="button" onClick={() => setRequestVersion((value) => value + 1)}>
            <RefreshCw size={13} />
            {t('connectorDetails.skills.retry')}
          </button>
        </div>
      </div>
    )
  }

  return (
    <section className="connector-skills-surface" aria-labelledby="connector-skills-title">
      <div className="connector-skills-scope">
        <SkillGlyph size={20} quiet />
        <div>
          <h3 id="connector-skills-title">{t('connectorDetails.skills.title')}</h3>
          <p className="connector-skills-scope-title">
            {surface.summary || t('connectorDetails.skills.description')}
          </p>
          <p>{t('connectorDetails.skills.scopeNote')}</p>
        </div>
      </div>

      {catalog?.stale && (
        <div className="connector-skills-refresh-status">
          <RefreshCw size={13} className={catalog.revalidating ? 'animate-spin' : undefined} />
          {t('connectorDetails.skills.revalidating')}
        </div>
      )}
      {Boolean(error && catalog) && (
        <div className="connector-skills-refresh-status connector-skills-refresh-status--warning">
          <AlertTriangle size={13} />
          {t('connectorDetails.skills.refreshFailed')}
        </div>
      )}

      {loading && !catalog ? (
        <div className="connector-skills-list" aria-label={t('connectorDetails.skills.loading')}>
          {[0, 1, 2].map((index) => (
            <div key={index} className="connector-skill-row connector-skill-row--skeleton" aria-hidden="true">
              <span />
              <div><span /><span /></div>
            </div>
          ))}
        </div>
      ) : (
        <div className="connector-skills-list">
          {surface.associations.map((association) => (
            <AssociatedSkillRow
              key={association.skill}
              association={association}
              skill={catalogByName.get(association.skill)}
              t={t}
            />
          ))}
          {surface.packs.map((pack, index) => (
            <div key={`${pack.label}-${index}`} className="connector-skill-row connector-skill-row--pack">
              <div className="connector-skill-row-icon"><PackageOpen size={20} /></div>
              <div className="connector-skill-row-content">
                <div className="connector-skill-row-title-line">
                  <h3>{pack.label}</h3>
                  <span className="connector-skill-status connector-skill-status--info">
                    {t('connectorDetails.skills.relationship.providerPack')}
                  </span>
                </div>
                <p>{pack.description}</p>
                {pack.installCommand && <code className="connector-skill-pack-command">{pack.installCommand}</code>}
              </div>
            </div>
          ))}
        </div>
      )}
    </section>
  )
}

function AssociatedSkillRow({
  association,
  skill,
  t,
}: {
  association: ConnectorSkillAssociation
  skill?: AvailableSkillCatalogItem
  t: ReturnType<typeof useTranslation>['t']
}) {
  const sourceVisual = skill ? getSkillSourceVisual(skill.sourceKind) : null
  const description = skill?.description || association.description || t('connectorDetails.skills.noDescription')

  return (
    <div className={`connector-skill-row${skill ? '' : ' connector-skill-row--unavailable'}`}>
      <div className="connector-skill-row-icon"><SkillGlyph size={21} active={Boolean(skill)} /></div>
      <div className="connector-skill-row-content">
        <div className="connector-skill-row-title-line">
          <div className="min-w-0">
            <h3>{skill?.displayName || association.skill}</h3>
            <code>{association.skill}</code>
          </div>
          <span className={`connector-skill-status ${skill ? 'connector-skill-status--available' : 'connector-skill-status--missing'}`}>
            {skill ? t('connectorDetails.skills.available') : t('connectorDetails.skills.notInstalled')}
          </span>
        </div>
        <p>{description}</p>
        <div className="connector-skill-row-meta">
          <span>{t(RELATIONSHIP_KEYS[association.relationship] as any)}</span>
          {sourceVisual && <span>{sourceVisual.label}</span>}
          {skill?.mode && <span>{getSkillModeLabel(skill.mode)}</span>}
          {skill?.category && <span>{getSkillCategoryLabel(skill.category)}</span>}
          {association.requiresConnection && <span>{t('connectorDetails.skills.connectionRecommended')}</span>}
          {association.documentationUrl && (
            <a href={association.documentationUrl} target="_blank" rel="noopener noreferrer">
              <ExternalLink size={11} />
              {t('connectorDetails.skills.documentation')}
            </a>
          )}
        </div>
      </div>
    </div>
  )
}

export default ConnectorSkillsSurface
