import { SyncAction, SyncTarget, type SyncEvent } from '../../eventBus'
import type { GalleryItem, MainStore, StoreApiType } from '../types'
import { log } from '../utils'

export function createGallerySyncHandler(
  store: StoreApiType<MainStore>
): (event: SyncEvent) => Promise<void> {
  return async (event: SyncEvent): Promise<void> => {
    log(SyncTarget.GALLERY, event.action, event)

    // Gallery inventory scope is owned by GalleryModal + /gallery/items params.
    // This global handler must not perform selected-AI-only refetches because
    // that creates a second, stale frontend inventory owner. Active Gallery views
    // subscribe through useSyncSubscription/useSyncFocus and reload with their
    // own current scope.
    if (event.action === SyncAction.CREATED || event.action === SyncAction.REFRESH) {
      return
    }

    if (event.action === SyncAction.DELETED) {
      const { setGalleryItems, galleryItems } = store.getState()
      if (galleryItems && event.resource_id) {
        setGalleryItems?.(galleryItems.filter((item: GalleryItem) => item.id !== event.resource_id))
      }
    }
  }
}
