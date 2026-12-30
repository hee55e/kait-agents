import {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ElementType,
  type MouseEvent as ReactMouseEvent,
} from 'react'
import { ChevronDown, Grid2x2, Layers, LayoutGrid, PanelTop, X } from 'lucide-react'
import clsx from 'clsx'

import { useTranslation } from '../../locales'
import { buildProfileImageDerivativeSources } from '../../utils/profileImageDerivative'
import { toRenderableProfileImageUrl } from '../../utils/profileImageGuard'

import AIIdentityAvatar from '../ui/AIIdentityAvatar'

export type SidebarFavoriteItemKind = 'ai' | 'processor' | 'tool'

/**
 * Favorites presentation modes.
 *
 * - `deck`    gacha-style 3:4 cards with a persistent name plaque and a hover
 *             role line, collapsing the tail behind a "more" affordance.
 * - `hero`    the current AI promoted to a full-width banner above a denser deck.
 * - `compact` small square avatars with a single name line (density first).
 * - `legacy`  the original 32px avatar grid.
 *
 * The component default stays `legacy` so the existing board contract keeps
 * describing the original layout; the product default is applied by the caller.
 */
export type SidebarFavoritesBoardMode = 'legacy' | 'deck' | 'hero' | 'compact'

export const SIDEBAR_FAVORITES_BOARD_MODES: readonly SidebarFavoritesBoardMode[] = [
  'deck',
  'hero',
  'compact',
  'legacy',
]

export const DEFAULT_SIDEBAR_FAVORITES_BOARD_MODE: SidebarFavoritesBoardMode = 'deck'

export const SIDEBAR_FAVORITES_BOARD_MODE_STORAGE_KEY = 'kait_sidebar_favorites_board_mode'

const MODE_ICONS: Record<SidebarFavoritesBoardMode, ElementType<{ size?: number; className?: string }>> = {
  deck: Layers,
  hero: PanelTop,
  compact: Grid2x2,
  legacy: LayoutGrid,
}

/** Deck mode shows one screenful first; the tail stays one click away. */
const DECK_INITIAL_VISIBLE = 15

export interface SidebarFavoriteBoardItem {
  id: string
  kind: SidebarFavoriteItemKind
  label: string
  subtitle?: string
  icon: ElementType<{ size?: number; className?: string }>
  iconColor?: string
  profileImage?: string

  visualIdentity?: unknown
  inactive?: boolean
  current?: boolean
  onOpen: () => void
  onRemove: () => void
  onContextMenu?: (event: ReactMouseEvent<HTMLElement>) => void
}

interface SidebarFavoritesBoardProps {
  items: SidebarFavoriteBoardItem[]
  editing: boolean
  mode?: SidebarFavoritesBoardMode
}

/**
 * Labels arrive as "Aria 🎵 (Orchestrator)". The trailing parenthetical is the
 * role, so cards can show a short name and keep the role for the hover line.
 */
function splitFavoriteLabel(label: string): { name: string; role?: string } {
  const match = label.match(/^(.*?)\s*\(([^()]*)\)\s*$/)
  if (match && match[1].trim()) {
    return { name: match[1].trim(), role: match[2].trim() || undefined }
  }
  return { name: label.trim() }
}

/**
 * The hover line is one short line of text. A parenthetical role fits it, but a
 * free-form description can be a whole paragraph, so the subtitle fallback is
 * clipped to a phrase instead of being dumped into the card.
 */
const CARD_ROLE_MAX_CHARS = 42

function resolveCardRoleLine(role: string | undefined, subtitle: string | undefined): string | undefined {
  if (role) return role
  const trimmed = subtitle?.trim()
  if (!trimmed) return undefined
  if (trimmed.length <= CARD_ROLE_MAX_CHARS) return trimmed
  return `${trimmed.slice(0, CARD_ROLE_MAX_CHARS).trimEnd()}…`
}

interface FavoriteAvatarProps {
  item: SidebarFavoriteBoardItem
}

/** Legacy grid avatar: 32px identity avatar, image, or icon fallback. */
function FavoriteAvatar({ item }: FavoriteAvatarProps) {
  const profileImage = item.kind === 'ai' ? null : toRenderableProfileImageUrl(item.profileImage)
  const Icon = item.icon
  // 32px legacy tile; computed once rather than per attribute.
  const avatarSources = useMemo(
    () => (profileImage ? buildProfileImageDerivativeSources(item.profileImage, 32) : null),
    [item.profileImage, profileImage],
  )
  const [avatarDerivativeFailed, setAvatarDerivativeFailed] = useState(false)
  useEffect(() => {
    setAvatarDerivativeFailed(false)
  }, [profileImage])
  const activeAvatarSources = avatarDerivativeFailed ? null : avatarSources

  return (
    <span
      className={clsx(
        'sidebar-favorite-avatar',
        item.inactive && 'sidebar-favorite-avatar--inactive'
      )}
      aria-hidden="true"
    >
      {item.kind === 'ai' ? (
        <AIIdentityAvatar
          ai={{
            ai_instance_id: item.id,
            name: item.label,
            profile_image_url: item.profileImage,
            visual_identity: item.visualIdentity,
          }}
          decorative
          size={32}
          imageShape="rounded"
        />
      ) : profileImage ? (
        <img
          src={activeAvatarSources?.src ?? profileImage}
          srcSet={activeAvatarSources?.srcSet}
          sizes={activeAvatarSources?.sizes}
          alt=""
          loading="lazy"
          decoding="async"
          onError={() => {
            if (activeAvatarSources) setAvatarDerivativeFailed(true)
          }}
        />
      ) : (
        <span className={clsx('sidebar-favorite-avatar__fallback', item.iconColor)}>
          <Icon size={17} />
        </span>
      )}
    </span>
  )
}

interface FavoriteArtProps {
  item: SidebarFavoriteBoardItem
}

/**
 * Card art for the deck/hero/compact modes. A real profile image fills the
 * frame; an AI without one keeps its identity shell centered on a tinted
 * substrate instead of stretching a small mascot across the card.
 */
function FavoriteArt({ item }: FavoriteArtProps) {
  const profileImage = toRenderableProfileImageUrl(item.profileImage)
  const Icon = item.icon
  const imageRef = useRef<HTMLImageElement | null>(null)
  // null = not measured yet, 0 = unmeasurable (fall back to the original),
  // >0 = rendered edge in CSS px.
  const [displayEdge, setDisplayEdge] = useState<number | null>(null)

  // The card art box is driven by container queries (5 columns at 465px, 4 at
  // 17rem, 6 at 29rem), so its size cannot be assumed. Measure the art frame
  // before paint and request a source near that size; painting a full upload
  // into ~77px is what stair-steps the art.
  useLayoutEffect(() => {
    const node = imageRef.current
    if (!node) return
    const frame = node.parentElement ?? node
    const measure = () => {
      const rect = frame.getBoundingClientRect()
      const edge = Math.max(rect.width, rect.height)
      setDisplayEdge((previous) => {
        const next = edge > 0 ? Math.round(edge) : 0
        return previous === next ? previous : next
      })
    }
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(frame)
    return () => observer.disconnect()
  }, [profileImage])

  const derivativeSources = useMemo(
    () =>
      displayEdge && displayEdge > 0
        ? buildProfileImageDerivativeSources(item.profileImage, displayEdge)
        : null,
    [item.profileImage, displayEdge],
  )
  // A derivative is an optimization, never a dependency: if it cannot be
  // fetched, fall back to the original before leaving the card art empty.
  const [derivativeFailed, setDerivativeFailed] = useState(false)
  useEffect(() => {
    setDerivativeFailed(false)
  }, [profileImage])
  const activeDerivative = derivativeFailed ? null : derivativeSources

  if (profileImage) {
    return (
      <img
        ref={imageRef}
        className="sidebar-favorite-art__image"
        // Undefined until measured keeps the full upload from being fetched and
        // then immediately replaced; the layout effect resolves it pre-paint.
        src={activeDerivative?.src ?? (displayEdge === null ? undefined : profileImage)}
        srcSet={activeDerivative?.srcSet}
        sizes={activeDerivative?.sizes}
        alt=""
        loading="lazy"
        decoding="async"
        onError={() => {
          if (activeDerivative) setDerivativeFailed(true)
        }}
      />
    )
  }

  if (item.kind === 'ai') {
    return (
      <span className="sidebar-favorite-art__shell">
        <AIIdentityAvatar
          ai={{
            ai_instance_id: item.id,
            name: item.label,
            visual_identity: item.visualIdentity,
          }}
          decorative
          size={64}
          imageShape="rounded"
        />
      </span>
    )
  }

  return (
    <span className={clsx('sidebar-favorite-art__glyph', item.iconColor)}>
      <Icon size={26} />
    </span>
  )
}

interface FavoriteCardProps {
  item: SidebarFavoriteBoardItem
  editing: boolean
  variant: 'deck' | 'hero' | 'compact'
}

/**
 * These class names must stay as complete literals.
 *
 * The favorites styles live inside `@layer components`, and Tailwind only keeps
 * a component rule when the full class name appears in the content scan. A
 * template literal such as `sidebar-favorite-card--${variant}` leaves only the
 * prefix visible, so the `--deck` rule was tree-shaken out of the shipped
 * stylesheet and the cards collapsed to 2px. Keep the names spelled out.
 */
const CARD_VARIANT_CLASS: Record<FavoriteCardProps['variant'], string> = {
  deck: 'sidebar-favorite-card--deck',
  hero: 'sidebar-favorite-card--hero',
  compact: 'sidebar-favorite-card--compact',
}

const CARD_WRAP_VARIANT_CLASS: Record<FavoriteCardProps['variant'], string> = {
  deck: 'sidebar-favorite-card-wrap--deck',
  hero: 'sidebar-favorite-card-wrap--hero',
  compact: 'sidebar-favorite-card-wrap--compact',
}

function FavoriteCard({ item, editing, variant }: FavoriteCardProps) {
  const { t } = useTranslation()
  const { name, role } = splitFavoriteLabel(item.label)
  const roleLine = resolveCardRoleLine(role, item.subtitle)

  return (
    <div className={clsx('sidebar-favorite-card-wrap', CARD_WRAP_VARIANT_CLASS[variant])}>
      <button
        type="button"
        className={clsx(
          'sidebar-favorite-card',
          CARD_VARIANT_CLASS[variant],
          item.current && 'sidebar-favorite-card--current',
          item.inactive && 'sidebar-favorite-card--inactive'
        )}
        onClick={(event) => {
          if (!editing && event.detail <= 1) item.onOpen()
        }}
        onContextMenu={item.onContextMenu}
        aria-label={item.label}
        title={[item.label, item.subtitle].filter(Boolean).join('\n')}
      >
        <span className="sidebar-favorite-art" aria-hidden="true">
          <FavoriteArt item={item} />
        </span>
        <span className="sidebar-favorite-card__plaque">
          <span className="sidebar-favorite-card__name">{name}</span>
          {roleLine && <span className="sidebar-favorite-card__role">{roleLine}</span>}
        </span>
        {item.current && (
          <span
            className="sidebar-favorite-card__current-dot"
            title={t('sidebarPanel.favoritesBoard.current')}
            aria-hidden="true"
          />
        )}
      </button>
      {editing && (
        <button
          type="button"
          className="sidebar-favorite-tile__remove"
          onClick={(event) => {
            event.stopPropagation()
            item.onRemove()
          }}
          title={t('sidebarPanel.favoritesBoard.remove', { name: item.label })}
          aria-label={t('sidebarPanel.favoritesBoard.remove', { name: item.label })}
        >
          <X size={11} />
        </button>
      )}
    </div>
  )
}

function LegacyGrid({ items, editing }: SidebarFavoritesBoardProps) {
  const { t } = useTranslation()

  return (
    <div className="sidebar-favorites-grid" role="list">
      {items.map((item) => (
        <div key={`${item.kind}:${item.id}`} className="sidebar-favorite-tile-wrap" role="listitem">
          <button
            type="button"
            className={clsx(
              'sidebar-favorite-tile',
              item.current && 'sidebar-favorite-tile--current'
            )}
            onClick={(event) => {
              if (!editing && event.detail <= 1) item.onOpen()
            }}
            onContextMenu={item.onContextMenu}
            aria-label={item.label}
            title={[item.label, item.subtitle].filter(Boolean).join('\n')}
          >
            <FavoriteAvatar item={item} />
            <span className="sidebar-favorite-tile__name">{item.label}</span>
            {item.current && (
              <span
                className="sidebar-favorite-tile__current-dot"
                title={t('sidebarPanel.favoritesBoard.current')}
                aria-label={t('sidebarPanel.favoritesBoard.current')}
              />
            )}
          </button>
          {editing && (
            <button
              type="button"
              className="sidebar-favorite-tile__remove"
              onClick={(event) => {
                event.stopPropagation()
                item.onRemove()
              }}
              title={t('sidebarPanel.favoritesBoard.remove', { name: item.label })}
              aria-label={t('sidebarPanel.favoritesBoard.remove', { name: item.label })}
            >
              <X size={11} />
            </button>
          )}
        </div>
      ))}
    </div>
  )
}

const SidebarFavoritesBoard = memo(function SidebarFavoritesBoard({
  items,
  editing,
  mode = 'legacy',
}: SidebarFavoritesBoardProps) {
  const { t } = useTranslation()
  const [expanded, setExpanded] = useState(false)

  // Collapse back to the first screenful whenever the visible set changes shape.
  useEffect(() => {
    setExpanded(false)
  }, [mode, items.length])

  if (mode === 'legacy') {
    return (
      <div className="sidebar-favorites-board" data-editing={editing ? 'true' : 'false'} data-mode="legacy">
        <LegacyGrid items={items} editing={editing} />
      </div>
    )
  }

  if (mode === 'compact') {
    return (
      <div className="sidebar-favorites-board" data-editing={editing ? 'true' : 'false'} data-mode="compact">
        <div className="sidebar-favorites-compact">
          {items.map((item) => (
            <FavoriteCard key={`${item.kind}:${item.id}`} item={item} editing={editing} variant="compact" />
          ))}
        </div>
      </div>
    )
  }

  if (mode === 'hero') {
    const heroItem = items.find((item) => item.current) ?? items[0]
    const restItems = items.filter((item) => item !== heroItem)

    return (
      <div className="sidebar-favorites-board" data-editing={editing ? 'true' : 'false'} data-mode="hero">
        <div className="sidebar-favorites-hero">
          {heroItem && (
            <FavoriteCard item={heroItem} editing={editing} variant="hero" />
          )}
          <div className="sidebar-favorites-deck">
            {restItems.map((item) => (
              <FavoriteCard key={`${item.kind}:${item.id}`} item={item} editing={editing} variant="deck" />
            ))}
          </div>
        </div>
      </div>
    )
  }

  const visibleItems = expanded ? items : items.slice(0, DECK_INITIAL_VISIBLE)
  const hiddenCount = items.length - visibleItems.length

  return (
    <div className="sidebar-favorites-board" data-editing={editing ? 'true' : 'false'} data-mode="deck">
      <div className="sidebar-favorites-deck">
        {visibleItems.map((item) => (
          <FavoriteCard key={`${item.kind}:${item.id}`} item={item} editing={editing} variant="deck" />
        ))}
      </div>
      {(hiddenCount > 0 || expanded) && (
        <button
          type="button"
          className="sidebar-favorites-more"
          onClick={() => setExpanded((value) => !value)}
        >
          <ChevronDown
            size={11}
            className={clsx('sidebar-favorites-more__chevron', expanded && 'sidebar-favorites-more__chevron--open')}
          />
          {expanded
            ? t('sidebarPanel.favoritesBoard.showLess')
            : t('sidebarPanel.favoritesBoard.more', { count: hiddenCount })}
        </button>
      )}
    </div>
  )
})

interface SidebarFavoritesModeMenuProps {
  mode: SidebarFavoritesBoardMode
  onChange: (mode: SidebarFavoritesBoardMode) => void
}

/**
 * Compact mode picker for the favorites section header. Four icon buttons would
 * crowd the header next to the edit action, so the modes live behind one menu.
 */
export function SidebarFavoritesModeMenu({ mode, onChange }: SidebarFavoritesModeMenuProps) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const rootRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (!open) return

    const handlePointerDown = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) setOpen(false)
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false)
    }

    document.addEventListener('mousedown', handlePointerDown)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('mousedown', handlePointerDown)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [open])

  const ModeIcon = MODE_ICONS[mode]

  return (
    <div className="sidebar-favorites-mode" ref={rootRef}>
      <button
        type="button"
        className="sidebar-favorites-edit-button sidebar-favorites-mode__trigger"
        aria-haspopup="menu"
        aria-expanded={open}
        title={t('sidebarPanel.favoritesBoard.modeLabel')}
        aria-label={t('sidebarPanel.favoritesBoard.modeLabel')}
        onClick={() => setOpen((value) => !value)}
      >
        <ModeIcon size={12} />
      </button>
      {open && (
        <div className="sidebar-favorites-mode__menu" role="menu">
          {SIDEBAR_FAVORITES_BOARD_MODES.map((option) => {
            const Icon = MODE_ICONS[option]
            return (
              <button
                key={option}
                type="button"
                role="menuitemradio"
                aria-checked={option === mode}
                className={clsx(
                  'sidebar-favorites-mode__option',
                  option === mode && 'sidebar-favorites-mode__option--active'
                )}
                onClick={() => {
                  onChange(option)
                  setOpen(false)
                }}
              >
                <Icon size={12} />
                <span>{t(`sidebarPanel.favoritesBoard.mode.${option}`)}</span>
              </button>
            )
          })}
        </div>
      )}
    </div>
  )
}

export default SidebarFavoritesBoard
