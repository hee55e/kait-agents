type PreloadStorage = Pick<Storage, 'getItem'> | null | undefined

function readLocationSearch(): string {
  return typeof window === 'undefined' ? '' : window.location.search
}

function readLocalStorage(): PreloadStorage {
  return typeof window === 'undefined' ? null : window.localStorage
}

export function shouldPreloadChatBlocks(
  locationSearch = readLocationSearch(),
  storage: PreloadStorage = readLocalStorage()
): boolean {
  const query = new URLSearchParams(locationSearch)
  const lowMemory = query.get('lowMemory') === '1' || query.get('lowMemory') === 'true'
  if (lowMemory) return false

  const queryValue = query.get('preloadChatBlocks')
  if (queryValue === '0' || queryValue === 'false') return false
  if (queryValue === '1' || queryValue === 'true') return true

  const stored = storage?.getItem('kait-preload-chat-blocks')
  if (stored === '0' || stored === 'false') return false
  if (stored === '1' || stored === 'true') return true

  const envValue = String(import.meta.env.VITE_KAIT_STUDIO_PRELOAD_CHAT_BLOCKS || '').trim().toLowerCase()
  if (envValue === '0' || envValue === 'false') return false
  if (envValue === '1' || envValue === 'true') return true

  return false
}
