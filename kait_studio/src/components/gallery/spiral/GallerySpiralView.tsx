import { AudioLines, Pause, Rotate3d, Video } from 'lucide-react'
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from '../../../locales'
import type { SpiralGalleryItem } from './spiralItemModel'
import {
  SPIRAL_OPEN_TOLERANCE_STEP_RATIO,
  SPIRAL_STEP_DEG,
  SPIRAL_VIDEO_PLAY_STEP_RATIO,
  buildSpiralCardSlices,
  getSpiralCardPose,
  getSpiralDepthBucket,
  getSpiralWindow,
  normalizeSpiralAngle,
  resolveSpiralGeometry,
  type SpiralCardPose,
  type SpiralGeometry,
  type SpiralWindow,
} from './spiralMath'
import { useSpiralInteraction } from './useSpiralInteraction'
import './gallerySpiral.css'

const SPIRAL_AUTO_ROTATE_STORAGE_KEY = 'kait_gallery_spiral_auto_rotate'

// 카드 곡면: 슬라이스들을 원통 호 위에 접선 배치해 `)` 형태의 연속 곡선을 만든다.
// 값은 전부 카드 폭 비율이라 카드 크기(CSS 변수)가 바뀌어도 그대로 성립한다.
const SPIRAL_CARD_SLICES = buildSpiralCardSlices()

function resolveInitialSpiralAutoRotate(): boolean {
  try {
    const raw = localStorage.getItem(SPIRAL_AUTO_ROTATE_STORAGE_KEY)
    if (raw === '0') return false
    if (raw === '1') return true
  } catch {
    // ignore persistence failures
  }
  if (typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
    return false
  }
  return true
}

interface SpiralCardProps {
  item: SpiralGalleryItem
  index: number
  getInitialPose: (index: number) => SpiralCardPose
  registerCard: (index: number, el: HTMLButtonElement | null) => void
  registerVideo: (index: number, el: HTMLVideoElement | null) => void
  onCardClick: (index: number, itemId: string) => void
}

// 윈도우가 한 칸 이동할 때마다 부모가 재렌더되므로, 유지되는 카드는 memo로
// 리콘실리에이션을 건너뛴다. 포즈/깊이 갱신은 전부 applyFrame이 명령형으로 소유한다.
const SpiralCard = memo(function SpiralCard({
  item,
  index,
  getInitialPose,
  registerCard,
  registerVideo,
  onCardClick,
}: SpiralCardProps) {
  const pose = getInitialPose(index)
  const thumbnailUrl = item.thumbnailUrl

  const cardRef = useCallback((el: HTMLButtonElement | null) => registerCard(index, el), [index, registerCard])
  const videoRef = useCallback((el: HTMLVideoElement | null) => registerVideo(index, el), [index, registerVideo])
  const handleClick = useCallback(() => onCardClick(index, item.id), [index, item.id, onCardClick])

  return (
    <button
      ref={cardRef}
      type="button"
      className="gallery-spiral-card"
      style={{ transform: pose.transform }}
      data-front={pose.isFront ? 'true' : undefined}
      data-depth={getSpiralDepthBucket(pose.relativeDeg)}
      data-index={index}
      onClick={handleClick}
      aria-label={item.title}
    >
      {item.mediaType === 'video' && item.mediaUrl ? (
        <span className="gallery-spiral-card-media">
          <video
            ref={videoRef}
            src={item.mediaUrl}
            poster={item.thumbnailUrl ?? undefined}
            muted
            loop
            playsInline
            preload="none"
          />
        </span>
      ) : thumbnailUrl ? (
        <span className="gallery-spiral-card-curve" aria-hidden="true">
          {SPIRAL_CARD_SLICES.map((slice) => (
            <span
              key={slice.index}
              className={`gallery-spiral-slice${slice.index === 0 ? ' is-first' : ''}${slice.index === SPIRAL_CARD_SLICES.length - 1 ? ' is-last' : ''}`}
              style={{
                width: `calc(var(--spiral-card-w) * ${slice.widthFraction})`,
                marginLeft: `calc(var(--spiral-card-w) * ${-slice.widthFraction / 2})`,
                transform: `translateX(calc(var(--spiral-card-w) * ${slice.xFraction})) translateZ(calc(var(--spiral-card-w) * ${slice.zFraction})) rotateY(${slice.rotateDeg}deg)`,
              }}
            >
              <img
                src={thumbnailUrl}
                srcSet={item.thumbnailSrcSet}
                sizes={item.thumbnailSrcSet ? '340px' : undefined}
                alt=""
                loading="lazy"
                decoding="async"
                draggable={false}
                style={{ marginLeft: `calc(var(--spiral-card-w) * ${-slice.imageOffsetFraction})` }}
              />
              <span
                className="gallery-spiral-slice-shade"
                style={{ background: `linear-gradient(90deg, rgba(0, 0, 0, ${slice.shadeStartAlpha}), rgba(0, 0, 0, ${slice.shadeEndAlpha}))` }}
              />
            </span>
          ))}
        </span>
      ) : (
        <span className="gallery-spiral-card-placeholder" aria-hidden="true">
          {item.mediaType === 'video' ? <Video size={20} /> : item.mediaType === 'audio' ? <AudioLines size={20} /> : null}
        </span>
      )}
      {item.mediaType !== 'image' && item.thumbnailUrl && (
        <span className="gallery-spiral-card-media-chip" aria-hidden="true">
          {item.mediaType === 'video' ? <Video size={12} /> : <AudioLines size={12} />}
        </span>
      )}
    </button>
  )
})

interface GallerySpiralViewProps {
  items: SpiralGalleryItem[]
  onOpenItem: (id: string) => void
  autoPlayVideos: boolean
}

function GallerySpiralView({ items, onOpenItem, autoPlayVideos }: GallerySpiralViewProps) {
  const { t } = useTranslation()
  const rootRef = useRef<HTMLDivElement | null>(null)
  const sceneRef = useRef<HTMLDivElement | null>(null)
  const cardRefs = useRef(new Map<number, HTMLButtonElement>())
  const videoRefs = useRef(new Map<number, HTMLVideoElement>())
  const nameTagRef = useRef<HTMLDivElement | null>(null)
  const nameTagThumbRef = useRef<HTMLImageElement | null>(null)
  const nameTagTitleRef = useRef<HTMLSpanElement | null>(null)
  const geometryRef = useRef<SpiralGeometry>(resolveSpiralGeometry(
    typeof window !== 'undefined' ? window.innerWidth : 0,
    typeof window !== 'undefined' ? window.innerHeight : 0,
  ))
  const itemCountRef = useRef(items.length)
  const itemsRef = useRef(items)
  const autoPlayVideosRef = useRef(autoPlayVideos)

  // 렌더 중 ref 쓰기는 React Compiler bailout 사유라 effect로 동기화한다.
  // 소비자(applyFrame/포인터 핸들러)는 전부 커밋 이후에 돌므로 타이밍은 동일하다.
  useEffect(() => {
    itemCountRef.current = items.length
    itemsRef.current = items
    autoPlayVideosRef.current = autoPlayVideos
  })

  const windowRef = useRef<SpiralWindow>(getSpiralWindow(0, items.length, SPIRAL_STEP_DEG))
  const [windowRange, setWindowRange] = useState<SpiralWindow>(() => windowRef.current)
  const [autoRotate, setAutoRotate] = useState<boolean>(() => resolveInitialSpiralAutoRotate())

  const applyFrame = useCallback((rotationDeg: number) => {
    const geometry = geometryRef.current
    const count = itemCountRef.current
    const nextWindow = getSpiralWindow(rotationDeg, count, geometry.stepDeg)
    if (nextWindow.start !== windowRef.current.start || nextWindow.end !== windowRef.current.end) {
      windowRef.current = nextWindow
      setWindowRange(nextWindow)
    }
    cardRefs.current.forEach((cardEl, index) => {
      const pose = getSpiralCardPose(index, rotationDeg, geometry)
      cardEl.style.transform = pose.transform
      // 주의: 카드에 opacity를 쓰면 grouping으로 preserve-3d 자식이 평면화되어
      // 슬라이스 곡면이 사라진다. 깊이 페이드는 data-depth 버킷 CSS(leaf)가 맡는다.
      if (pose.isFront) {
        cardEl.dataset.front = 'true'
      } else {
        delete cardEl.dataset.front
      }
      const depth = getSpiralDepthBucket(pose.relativeDeg)
      if (cardEl.dataset.depth !== depth) {
        cardEl.dataset.depth = depth
      }
      const video = videoRefs.current.get(index)
      if (video) {
        const shouldPlay = autoPlayVideosRef.current
          && Math.abs(pose.relativeDeg) < geometry.stepDeg * SPIRAL_VIDEO_PLAY_STEP_RATIO
        const marked = video.dataset.spiralPlaying === '1'
        if (shouldPlay && !marked) {
          video.dataset.spiralPlaying = '1'
          video.play().catch(() => {
            // autoplay can be rejected; poster keeps the card meaningful
          })
        } else if (!shouldPlay && marked) {
          video.dataset.spiralPlaying = '0'
          video.pause()
        }
      }
    })
  }, [])

  const {
    rotationRef,
    isDraggingRef,
    stageRef,
    stageHandlers,
    snapToIndex,
    consumeDragClick,
    requestFrame,
  } = useSpiralInteraction({
    itemCount: items.length,
    stepDeg: SPIRAL_STEP_DEG,
    autoRotate,
    onFrame: applyFrame,
  })

  useLayoutEffect(() => {
    const root = rootRef.current
    if (!root) return
    const measure = () => {
      geometryRef.current = resolveSpiralGeometry(root.clientWidth, root.clientHeight)
      // 씬을 반지름만큼 뒤로 밀어 정면 카드가 1:1 스케일이 되게 한다.
      // 씬이 z=0에 있으면 정면 카드가 translateZ(반지름)만큼 카메라에 붙어
      // 원근 확대(~1.7배)로 부풀며 이웃 카드를 덮는다.
      if (sceneRef.current) {
        sceneRef.current.style.transform = `translateZ(${-geometryRef.current.radiusPx}px)`
      }
      requestFrame()
    }
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(root)
    return () => observer.disconnect()
  }, [requestFrame])

  useEffect(() => {
    try {
      localStorage.setItem(SPIRAL_AUTO_ROTATE_STORAGE_KEY, autoRotate ? '1' : '0')
    } catch {
      // ignore persistence failures
    }
  }, [autoRotate])

  useEffect(() => {
    requestFrame()
  }, [autoPlayVideos, requestFrame])

  const getInitialPose = useCallback((index: number) => (
    getSpiralCardPose(index, rotationRef.current, geometryRef.current)
  ), [rotationRef])

  const handleCardClick = useCallback((index: number, itemId: string) => {
    if (consumeDragClick()) return
    const geometry = geometryRef.current
    const relativeDeg = normalizeSpiralAngle(index * geometry.stepDeg + rotationRef.current)
    if (Math.abs(relativeDeg) < geometry.stepDeg * SPIRAL_OPEN_TOLERANCE_STEP_RATIO) {
      onOpenItem(itemId)
    } else {
      snapToIndex(index)
    }
  }, [consumeDragClick, onOpenItem, rotationRef, snapToIndex])

  const hideNameTag = useCallback(() => {
    const tag = nameTagRef.current
    if (tag) tag.dataset.visible = '0'
  }, [])

  const handleStagePointerOver = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    const tag = nameTagRef.current
    if (!tag) return
    const cardEl = (event.target as HTMLElement).closest?.('.gallery-spiral-card') as HTMLElement | null
    if (!cardEl || isDraggingRef.current) {
      tag.dataset.visible = '0'
      return
    }
    const item = itemsRef.current[Number(cardEl.dataset.index)]
    if (!item) {
      tag.dataset.visible = '0'
      return
    }
    if (nameTagTitleRef.current) nameTagTitleRef.current.textContent = item.title
    const thumb = nameTagThumbRef.current
    if (thumb) {
      if (item.thumbnailUrl) {
        thumb.src = item.thumbnailUrl
        thumb.style.display = ''
      } else {
        thumb.style.display = 'none'
      }
    }
    tag.dataset.visible = '1'
  }, [isDraggingRef])

  const handleStagePointerMove = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    stageHandlers.onPointerMove(event)
    const tag = nameTagRef.current
    const root = rootRef.current
    if (!tag || !root) return
    if (isDraggingRef.current) {
      tag.dataset.visible = '0'
      return
    }
    const rect = root.getBoundingClientRect()
    tag.style.transform = `translate3d(${Math.round(event.clientX - rect.left + 14)}px, ${Math.round(event.clientY - rect.top + 20)}px, 0)`
  }, [isDraggingRef, stageHandlers])

  const handleStagePointerDown = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    hideNameTag()
    stageHandlers.onPointerDown(event)
  }, [hideNameTag, stageHandlers])

  const handleStagePointerLeave = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    hideNameTag()
    stageHandlers.onPointerLeave(event)
  }, [hideNameTag, stageHandlers])

  const registerCard = useCallback((index: number, cardEl: HTMLButtonElement | null) => {
    if (cardEl) {
      cardRefs.current.set(index, cardEl)
    } else {
      cardRefs.current.delete(index)
    }
  }, [])

  const registerVideo = useCallback((index: number, videoEl: HTMLVideoElement | null) => {
    if (videoEl) {
      videoRefs.current.set(index, videoEl)
    } else {
      videoRefs.current.delete(index)
    }
  }, [])

  const mountedEntries = useMemo(() => {
    const entries: Array<{ item: SpiralGalleryItem; index: number }> = []
    const end = Math.min(windowRange.end, items.length)
    for (let index = Math.max(0, windowRange.start); index < end; index++) {
      entries.push({ item: items[index], index })
    }
    return entries
  }, [items, windowRange])

  if (items.length === 0) return null

  return (
    <div ref={rootRef} className="gallery-spiral-root">
      <div
        ref={stageRef}
        className="gallery-spiral-stage"
        role="group"
        aria-label={t('gallery.modal.layout.spiral')}
        {...stageHandlers}
        onPointerDown={handleStagePointerDown}
        onPointerMove={handleStagePointerMove}
        onPointerLeave={handleStagePointerLeave}
        onPointerOver={handleStagePointerOver}
      >
        <div ref={sceneRef} className="gallery-spiral-scene">
          {mountedEntries.map(({ item, index }) => (
            <SpiralCard
              key={item.id}
              item={item}
              index={index}
              getInitialPose={getInitialPose}
              registerCard={registerCard}
              registerVideo={registerVideo}
              onCardClick={handleCardClick}
            />
          ))}
        </div>
      </div>
      <div ref={nameTagRef} className="gallery-spiral-nametag" data-visible="0" aria-hidden="true">
        <img ref={nameTagThumbRef} alt="" draggable={false} />
        <span ref={nameTagTitleRef} />
      </div>
      <button
        type="button"
        className={`gallery-spiral-autorotate ${autoRotate ? 'active' : ''}`}
        onClick={() => setAutoRotate((prev) => !prev)}
        title={autoRotate ? t('gallery.modal.spiral.autoRotateOn') : t('gallery.modal.spiral.autoRotateOff')}
        aria-label={autoRotate ? t('gallery.modal.spiral.turnOffAutoRotate') : t('gallery.modal.spiral.turnOnAutoRotate')}
        aria-pressed={autoRotate}
      >
        {autoRotate ? <Pause size={14} /> : <Rotate3d size={14} />}
      </button>
    </div>
  )
}

export default GallerySpiralView
