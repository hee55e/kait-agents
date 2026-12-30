import { ExternalLink } from 'lucide-react'
import { type CSSProperties, useId, useState } from 'react'

import { resolveMediaUrlForRender } from '../../../../utils/mediaUrl'
import { routeExternalLinkToBrowserViewport } from '../../browser/viewportBridge'
import type { RichMediaBlock, RichMediaItem } from '../richMedia'
import { AudioCard, ImageCard, VideoCard } from './MediaEmbedRenderer'
import { RichMediaCompare } from './RichMediaCompare'
import './richMedia.css'

type Dimensions = { width: number; height: number }

function observedRatio({ width, height }: Dimensions): string {
  let a = width
  let b = height
  while (b) [a, b] = [b, a % b]
  return `${width / a}:${height / a}`
}

/**
 * Same proportion, not identical pixels: 256x256 and 512x512 agree, and so do 1000x1001 and
 * 1000x1000 — a tenth of a percent of letterbox is not worth keeping a wrong frame for.
 */
const RATIO_TOLERANCE = 0.005
function sameRasterRatio(a: Dimensions, b: Dimensions): boolean {
  if (!(a.width > 0 && a.height > 0 && b.width > 0 && b.height > 0)) return false
  const left = a.width / a.height
  const right = b.width / b.height
  return Math.abs(left - right) <= RATIO_TOLERANCE * Math.max(left, right)
}

function sourceHref(url: string): string | undefined {
  try {
    const parsed = new URL(url)
    return /^https?:$/.test(parsed.protocol) ? parsed.href : undefined
  } catch {
    return undefined
  }
}

function ItemCopy({ item, number }: { item: RichMediaItem; number?: number }) {
  const href = item.source ? sourceHref(item.source.url) : undefined
  return (
    <div className="rich-media__copy">
      {(item.title || item.badge) && (
        <div className="rich-media__heading">
          {item.title && (
            <p className="rich-media__item-title">
              {number !== undefined && <span aria-hidden="true">{number}. </span>}
              <strong>{item.title}</strong>
            </p>
          )}
          {item.badge && <span className="rich-media__badge">{item.badge}</span>}
        </div>
      )}
      {!!item.meta?.length && (
        <ul className="rich-media__meta" aria-label="Details">
          {item.meta.map((detail, index) => <li key={index}>{detail}</li>)}
        </ul>
      )}
      {item.description && <p className="rich-media__description">{item.description}</p>}
      {href && (
        <a
          className="rich-media__source"
          href={href}
          target="_blank"
          rel="noopener noreferrer"
          onClick={(event) => routeExternalLinkToBrowserViewport(href, event)}
        >
          <span>{item.source?.label || 'Source'}</span>
          <ExternalLink size={13} aria-hidden="true" />
        </a>
      )}
    </div>
  )
}

function ItemImage({ item, onImageLoad }: {
  item: RichMediaItem & { image: string }
  onImageLoad?: (dimensions: Dimensions) => void
}) {
  const filePath = /^(?:[a-z]:[\\/]|\\\\)/i.test(item.image) ? item.image : undefined
  return (
    <ImageCard
      url={resolveMediaUrlForRender(item.image) || item.image}
      filePath={filePath}
      alt={item.alt || item.title || 'Image'}
      appearance="plain"
      className="rich-media__image-card"
      surfaceClassName="rich-media__image-surface"
      mediaClassName="rich-media__image"
      onImageLoad={onImageLoad}
    />
  )
}

function NaturalFigure({ item }: { item: RichMediaItem & { image: string } }) {
  const [dimensions, setDimensions] = useState<Dimensions | null>(null)
  return (
    <figure className="rich-media__figure">
      <ItemImage
        item={item}
        onImageLoad={(next) => {
          if (Number.isInteger(next.width) && Number.isInteger(next.height)
            && next.width > 0 && next.height > 0) {
            setDimensions((current) => current?.width === next.width && current.height === next.height
              ? current : next)
          }
        }}
      />
      <figcaption className="rich-media__caption">
        <ItemCopy item={item} />
        {dimensions && (
          <p className="rich-media__dimensions" data-rich-media-dimensions={`${dimensions.width}x${dimensions.height}`}>
            {dimensions.width} × {dimensions.height} px · {observedRatio(dimensions)}
          </p>
        )}
      </figcaption>
    </figure>
  )
}

function AnnotatedFigure({ item }: { item: RichMediaItem & { image: string } }) {
  const [dimensions, setDimensions] = useState<Dimensions | null>(null)
  const points = item.points ?? []
  return (
    <figure className="rich-media__figure">
      <div className="rich-media__annotation-mat">
        <div
          className="rich-media__annotation-plane"
          style={dimensions ? { maxWidth: `min(100%, ${dimensions.width}px, ${44 * dimensions.width / dimensions.height}rem)` } : undefined}
          onErrorCapture={() => setDimensions(null)}
        >
          <ItemImage item={item} onImageLoad={(size) => setDimensions(size.width > 0 && size.height > 0 ? size : null)} />
          {dimensions && (
            // Use the actual raster ratio, not the card height (which can include media controls).
            <div aria-hidden="true" className="rich-media__pins" style={{ aspectRatio: `${dimensions.width} / ${dimensions.height}` }}>
              {points.map(({ x, y, n }) => (
                <span key={n} className="rich-media__pin" style={{ left: `${x * 100}%`, top: `${y * 100}%` }}>{n}</span>
              ))}
            </div>
          )}
        </div>
      </div>
      <figcaption className="rich-media__caption">
        <ItemCopy item={item} />
        <ol className="rich-media__legend" aria-label="Annotations" role="list">
          {points.map(({ n, text }) => (
            <li key={n} value={n}><span className="rich-media__key">{n}</span><span>{text}</span></li>
          ))}
        </ol>
      </figcaption>
    </figure>
  )
}

function Specs({ item }: { item: RichMediaItem }) {
  return (
    <dl className="rich-media__specs">
      {item.specs?.map(({ k, v, accent }, index) => (
        <div key={index} className="rich-media__spec-row" data-accent={accent || undefined}>
          <dt>{k}</dt><dd>{v}</dd>
        </div>
      ))}
    </dl>
  )
}

export default function RichMediaRenderer({ block }: { block: RichMediaBlock }) {
  const titleId = useId()
  const { layout } = block
  const declaredRatio = layout !== 'figure' && layout !== 'annotate' ? block.ratio : undefined
  // A declared frame is a wire instruction, so it stays on the element. What the raster actually is
  // gets measured instead of assumed, and only a unanimous measurement replaces the frame the
  // pictures are fitted into — otherwise the frame is a guess that shows up as empty margins.
  const [measured, setMeasured] = useState<Record<number, Dimensions>>({})
  const recordSize = (key: number, next: Dimensions) => {
    if (!(next.width > 0 && next.height > 0)) return
    setMeasured((current) => {
      const previous = current[key]
      return previous && previous.width === next.width && previous.height === next.height
        ? current : { ...current, [key]: next }
    })
  }
  // Keyed by item position, not by URL: the same picture twice is still two frames to fill, and a
  // URL key would collapse them into one measurement and never reach a verdict.
  const imageSlots = block.items.flatMap((item, index) => item.image ? [index] : [])
  const measuredSizes = imageSlots
    .map((index) => measured[index])
    .filter((size): size is Dimensions => !!size)
  // Only claim a measured frame where a frame is actually drawn. figure/annotate size themselves
  // from the raster, and list/gallery crop with cover, so a "measured" mark there would describe
  // a frame that does not exist.
  const usesFrame = declaredRatio !== undefined || layout === 'compare' || layout === 'spec'
  const unanimous = usesFrame && measuredSizes.length > 0 && measuredSizes.length === imageSlots.length
    && measuredSizes.every((size) => sameRasterRatio(size, measuredSizes[0]))
  const measuredRatio = unanimous ? observedRatio(measuredSizes[0]) : null
  const frameRatio = measuredRatio ?? declaredRatio
  const List = layout === 'list' || layout === 'sequence' ? 'ol' : 'ul'
  const items = (
    <List className="rich-media__items" role="list">
      {block.items.map((item, index) => (
        <li className="rich-media__item" key={`${index}:${item.image ?? item.video ?? item.audio ?? ''}`} data-rich-media-focus={layout === 'sequence' && block.focus === index + 1 || undefined} data-rich-media-item-image={item.image ? undefined : 'none'}>
          {layout === 'compare' && <p className="rich-media__label">{item.label}</p>}
          {layout === 'sequence' && <span className="rich-media__step" aria-hidden="true">{String(index + 1).padStart(2, '0')}</span>}
          {item.image && !item.video && <ItemImage item={{ ...item, image: item.image }} onImageLoad={(next) => recordSize(index, next)} />}
          {item.video && (
            <VideoCard
              url={resolveMediaUrlForRender(item.video) || item.video}
              poster={item.image ? resolveMediaUrlForRender(item.image) || item.image : undefined}
              className="rich-media__media-card"
              surfaceClassName="rich-media__media-surface"
              mediaClassName="rich-media__video"
              fileName={item.title}
            />
          )}
          {item.audio && (
            <AudioCard
              url={resolveMediaUrlForRender(item.audio) || item.audio}
              className="rich-media__media-card"
              fileName={item.title}
            />
          )}
          {layout === 'spec' ? (
            <div className="rich-media__details"><ItemCopy item={item} /><Specs item={item} /></div>
          ) : <ItemCopy item={item} number={layout === 'list' ? index + 1 : undefined} />}
        </li>
      ))}
    </List>
  )
  return (
    <section
      className={`rich-media rich-media--${block.layout}`}
      data-rich-media-layout={layout}
      data-rich-media-ratio={declaredRatio}
      data-rich-media-frame={measuredRatio ? 'measured' : undefined}
      data-rich-media-has-focus={block.focus !== undefined || undefined}
      data-rich-media-divider={layout === 'compare' ? block.divider !== false : undefined}
      style={frameRatio ? { '--rm-ratio': frameRatio.replace(':', ' / ') } as CSSProperties : undefined}
      aria-labelledby={block.title ? titleId : undefined}
    >
      {block.title && <h3 id={titleId} className="rich-media__title">{block.title}</h3>}
      {block.layout === 'figure' ? (
        <div className="rich-media__figures">
          {block.items.map((item, index) => item.image
            ? <NaturalFigure key={`${index}:${item.image}`} item={{ ...item, image: item.image }} />
            : null)}
        </div>
      ) : layout === 'annotate' && block.items[0].image ? (
        <AnnotatedFigure key={block.items[0].image} item={{ ...block.items[0], image: block.items[0].image }} />
      ) : layout === 'compare' && block.items.length === 2 && block.items[0].image && block.items[1].image ? (
        <RichMediaCompare key={JSON.stringify(block.items.map((item) => [item.image, item.label]))} items={[{ ...block.items[0], image: block.items[0].image }, { ...block.items[1], image: block.items[1].image }]}>{items}</RichMediaCompare>
      ) : items}
    </section>
  )
}
