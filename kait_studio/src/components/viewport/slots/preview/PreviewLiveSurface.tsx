import type { ReactNode } from 'react'

import { MEDIA_ICONS } from './constants'
import type { PreviewLiveItem, PreviewResolvedLiveLayout } from './types'
import { resolveMediaUrlForRender } from '../../../../utils/mediaUrl'
import { normalizeGalleryId } from '../../../../utils/galleryRealtime'

interface PreviewLiveSurfaceProps {
  activeItemId: string | null
  children: ReactNode
  items: PreviewLiveItem[]
  layout: PreviewResolvedLiveLayout
  onSelectItem: (itemId: string) => void
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function buildGroupCounts(items: PreviewLiveItem[]): Map<string, number> {
  const counts = new Map<string, number>()
  for (const item of items) {
    const groupId = normalizeText(item.group_id)
    if (!groupId) continue
    counts.set(groupId, (counts.get(groupId) || 0) + 1)
  }
  return counts
}

function PreviewLiveTile({
  active,
  groupCount,
  item,
  onClick,
}: {
  active: boolean
  groupCount?: number
  item: PreviewLiveItem
  onClick: () => void
}) {
  const MediaIcon = MEDIA_ICONS[item.media_type as keyof typeof MEDIA_ICONS] || MEDIA_ICONS.unknown
  const thumbUrl = resolveMediaUrlForRender(item.thumbnail_url || item.url)

  return (
    <button
      type="button"
      onClick={onClick}
      className="group overflow-hidden rounded-xl border text-left transition-all"
      style={{
        borderColor: active ? 'var(--viewport-accent)' : 'var(--viewport-divider)',
        backgroundColor: 'var(--viewport-surface)',
        boxShadow: active ? '0 0 0 1px var(--viewport-accent)' : 'none',
      }}
    >
      <div className="relative aspect-square overflow-hidden" style={{ backgroundColor: 'var(--viewport-muted-surface)' }}>
        {thumbUrl && item.media_type === 'image' && (
          <img
            src={thumbUrl}
            alt={item.title || 'Live preview'}
            className="h-full w-full object-cover transition-transform duration-200 group-hover:scale-[1.02]"
            loading="lazy"
          />
        )}
        {thumbUrl && item.media_type === 'video' && (
          <video
            src={thumbUrl}
            className="h-full w-full object-cover"
            muted
            playsInline
            preload="metadata"
          />
        )}
        {(!thumbUrl || (item.media_type !== 'image' && item.media_type !== 'video')) && (
          <div className="flex h-full w-full items-center justify-center">
            <MediaIcon className="h-10 w-10 text-ide-accent" />
          </div>
        )}

        <div className="absolute left-2 top-2 flex items-center gap-1">
          {item.isNew && (
            <span className="rounded px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wide" style={{
              backgroundColor: 'var(--viewport-accent)',
              color: 'var(--viewport-accent-text)',
            }}
            >
              new
            </span>
          )}
          {groupCount && groupCount > 1 && (
            <span className="rounded px-1.5 py-0.5 text-[10px]" style={{
              backgroundColor: 'rgba(15, 23, 42, 0.72)',
              color: '#fff',
            }}
            >
              x{groupCount}
            </span>
          )}
        </div>
      </div>

      <div className="space-y-1 px-3 py-2">
        <div className="truncate text-sm font-medium text-ide-text">
          {item.title || 'Generated media'}
        </div>
        <div className="truncate text-xs text-ide-muted">
          {item.prompt || item.description || item.source || item.media_type}
        </div>
      </div>
    </button>
  )
}

function PreviewLiveSurface({
  activeItemId,
  children,
  items,
  layout,
  onSelectItem,
}: PreviewLiveSurfaceProps) {
  if (items.length === 0) return <>{children}</>

  const groupCounts = buildGroupCounts(items)

  if (layout === 'grid') {
    return (
      <div className="h-full w-full overflow-auto p-4">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
          {items.map((item) => {
            const itemId = normalizeGalleryId(item.id) || item.id
            const groupId = normalizeText(item.group_id)
            return (
              <PreviewLiveTile
                key={`${itemId}:${item.url || item.thumbnail_url || item.file_path || 'live'}`}
                active={activeItemId === itemId}
                groupCount={groupId ? groupCounts.get(groupId) : undefined}
                item={item}
                onClick={() => onSelectItem(itemId)}
              />
            )
          })}
        </div>
      </div>
    )
  }

  return (
    <div className="flex h-full w-full min-h-0 flex-col">
      <div className="min-h-0 flex-1">
        {children}
      </div>
      {items.length > 1 && (
        <div
          className="border-t px-3 py-3"
          style={{
            backgroundColor: 'var(--viewport-surface)',
            borderColor: 'var(--viewport-divider)',
          }}
        >
          <div className="flex gap-2 overflow-x-auto">
            {items.map((item) => {
              const itemId = normalizeGalleryId(item.id) || item.id
              const groupId = normalizeText(item.group_id)
              return (
                <div key={`${itemId}:strip`} className="w-40 shrink-0">
                  <PreviewLiveTile
                    active={activeItemId === itemId}
                    groupCount={groupId ? groupCounts.get(groupId) : undefined}
                    item={item}
                    onClick={() => onSelectItem(itemId)}
                  />
                </div>
              )
            })}
          </div>
        </div>
      )}
    </div>
  )
}

export default PreviewLiveSurface
