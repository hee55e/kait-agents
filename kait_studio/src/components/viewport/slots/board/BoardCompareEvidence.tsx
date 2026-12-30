import { useEffect, useState } from 'react'
import { portfolioApi } from '../../../../api/portfolioApi'
import useTranslation from '../../../../locales'
import useStore from '../../../../stores/useStore'
import { isOwnUnboundBoard, readCompareEvidence, type CompareEvidenceItem } from './compareEvidence'
import type { BoardFrame, BoardSummary } from './boardTypes'

function EvidenceImage({ item }: { item: CompareEvidenceItem }) {
  const { ref, media_type, version, label } = item
  const { t } = useTranslation()
  const [state, setState] = useState<string | 'loading' | 'unavailable'>('loading')
  useEffect(() => {
    let active = true
    let objectUrl: string | undefined
    void (async () => {
      try {
        // Portfolio has no historical version URL. Verify the actual bytes before creating a display URL.
        const subtle = globalThis.crypto?.subtle
        if (!subtle) throw new Error('No safe version check')
        const blob = await portfolioApi.assetBlob(ref)
        if (!active) return
        if (blob.type !== media_type || blob.size === 0) throw new Error('Invalid evidence image')
        const digest = await subtle.digest('SHA-256', await blob.arrayBuffer())
        const hex = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('')
        if (version !== `sha256:${hex}`) throw new Error('Pinned version is unavailable')
        if (!active) return
        objectUrl = URL.createObjectURL(blob)
        setState(objectUrl)
      } catch {
        if (active) setState('unavailable')
      }
    })()
    return () => {
      active = false
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [ref, media_type, version])
  return <figure className="m-0 grid min-w-0 gap-1 [overflow-wrap:anywhere]">
    <figcaption className="whitespace-pre-wrap font-semibold">{label}</figcaption>
    {state === 'loading' || state === 'unavailable'
      ? <p role="status">{t(`compareEvidence.${state === 'loading' ? 'checkingVersion' : 'unavailable'}`)}</p>
      : <img src={state} alt={label} className="max-h-48 max-w-full object-contain" onError={() => setState('unavailable')} />}
    <code className="text-xs leading-normal">{version}</code>
  </figure>
}

export default function BoardCompareEvidence({ board, frame }: { board: BoardSummary; frame: BoardFrame }) {
  const { t } = useTranslation()
  const userId = useStore(state => state.auth?.isAuthenticated && state.auth.token ? state.auth.user?.user_id : null)
  const items = typeof userId === 'string' && isOwnUnboundBoard(board, userId) && frame.board_id === board.board_id ? readCompareEvidence(frame) : null
  return <section aria-label={t('compareEvidence.title')} className="board-property-group">
    <h3 className="board-property-title">{t('compareEvidence.title')}</h3>
    {items ? <div className="grid gap-3">{items.map(item => <EvidenceImage key={`${userId}:${frame.frame_id}:${item.ref}:${item.version}:${item.media_type}`} item={item} />)}</div>
      : <p role="status">{t('compareEvidence.unavailable')}</p>}
  </section>
}
