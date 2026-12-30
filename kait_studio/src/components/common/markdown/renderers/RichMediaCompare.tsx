import { type CSSProperties, type ReactNode, useId, useState } from 'react'

import { useTranslation } from '../../../../locales'
import { resolveMediaUrlForRender } from '../../../../utils/mediaUrl'
import type { RichMediaItem } from '../richMedia'

function sizeOf(image: HTMLImageElement) {
  return image.naturalWidth > 0 && image.naturalHeight > 0
    ? { width: image.naturalWidth, height: image.naturalHeight } : null
}

/** The overlap is opt-in; equal raster proportions are necessary, not evidence of aligned framing. */
export function RichMediaCompare({ items, children }: { items: [RichMediaItem, RichMediaItem]; children: ReactNode }) {
  const [overlap, setOverlap] = useState(false)
  const [cut, setCut] = useState(50)
  const [failure, setFailure] = useState(false)
  const [sizes, setSizes] = useState<ReturnType<typeof sizeOf>[]>([])
  const { locale } = useTranslation()
  const ko = locale === 'ko'
  const sliderId = useId()
  const [left, right] = sizes
  const ready = !!left && !!right && left.width * right.height === right.width * left.height
  const incompatible = !!left && !!right && !ready
  const start = () => { if (overlap) return; setFailure(false); setSizes([]); setCut(50); setOverlap(true) }

  return (
    <>
      <div className="rich-media__compare-modes" role="group" aria-label={ko ? '비교 방식' : 'Comparison mode'}>
        <button type="button" aria-pressed={!overlap} onClick={() => setOverlap(false)}>{ko ? '나란히' : 'Side by side'}</button>
        <button type="button" aria-pressed={overlap} onClick={start}>{ko ? '겹쳐 비교' : 'Overlap'}</button>
      </div>
      {overlap && !failure && !incompatible && (
        <div className="rich-media__wipe-control">
          <div className="rich-media__wipe" data-ready={ready}
            onPointerDown={(event) => {
              if (!ready || event.button !== 0 || !event.isPrimary) return
              event.currentTarget.setPointerCapture(event.pointerId)
              const bounds = event.currentTarget.getBoundingClientRect()
              if (bounds.width) setCut(Math.max(0, Math.min(100, Math.round((event.clientX - bounds.left) / bounds.width * 100))))
            }}
            onPointerMove={(event) => {
              if (!event.currentTarget.hasPointerCapture(event.pointerId)) return
              const bounds = event.currentTarget.getBoundingClientRect()
              if (bounds.width) setCut(Math.max(0, Math.min(100, Math.round((event.clientX - bounds.left) / bounds.width * 100))))
            }}
            style={ready && left ? {
              aspectRatio: `${left.width} / ${left.height}`, '--rm-cut': `${cut}%`,
            } as CSSProperties : undefined}>
            {items.map((item, index) => (
              <img key={index} alt={ready ? item.alt || item.title || item.label || '' : ''} src={resolveMediaUrlForRender(item.image) || item.image}
                draggable={false} onError={() => setFailure(true)}
                onLoad={(event) => {
                  const next = sizeOf(event.currentTarget)
                  if (!next) { setFailure(true); return }
                  setSizes((current) => { const updated = [...current]; updated[index] = next; return updated })
                }} />
            ))}
            {ready && <span className="rich-media__wipe-line" aria-hidden="true"><span>↔</span></span>}
          </div>
          {ready ? (
            <>
              <div className="rich-media__wipe-labels"><strong>{items[0].label}</strong><strong>{items[1].label}</strong></div>
              <label htmlFor={sliderId} className="rich-media__wipe-help">{ko ? '비교 경계 · 같은 구도의 이미지에 적합' : 'Comparison boundary · best for the same framing'}</label>
              <input id={sliderId} className="rich-media__wipe-range" type="range" min={0} max={100} value={cut}
                aria-valuetext={`${items[0].label} ${cut}%, ${items[1].label} ${100 - cut}%`}
                onChange={(event) => setCut(event.currentTarget.valueAsNumber)} />
            </>
          ) : <p role="status" className="rich-media__wipe-help">{ko ? '비교 이미지 불러오는 중' : 'Loading comparison images'}</p>}
        </div>
      )}
      {overlap && (failure || incompatible) && <p role="status" className="rich-media__wipe-help">
        {ko ? '이미지를 겹칠 수 없어 나란히 표시합니다.' : 'These images cannot be overlapped. Showing them side by side.'}
      </p>}
      <div className={overlap && ready && !failure ? 'rich-media__compare-details' : undefined}>{children}</div>
    </>
  )
}
