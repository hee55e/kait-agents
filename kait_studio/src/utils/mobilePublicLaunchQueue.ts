export const MOBILE_PUBLIC_LAUNCH_FILES_EVENT = 'kait:mobile-public-launch-files'

export interface MobilePublicLaunchFilesDetail {
  count: number
}

interface FileSystemFileHandleLike {
  getFile: () => Promise<File>
}

interface LaunchParamsLike {
  files?: FileSystemFileHandleLike[]
  targetURL?: string | URL | null
}

interface LaunchQueueLike {
  setConsumer: (consumer: (launchParams: LaunchParamsLike) => void | Promise<void>) => void
}

let launchQueueInstalled = false
let pendingLaunchFiles: File[] = []

function dispatchLaunchFilesReady(files: File[]): void {
  if (typeof window === 'undefined' || files.length === 0) return
  window.dispatchEvent(new CustomEvent<MobilePublicLaunchFilesDetail>(MOBILE_PUBLIC_LAUNCH_FILES_EVENT, {
    detail: { count: files.length },
  }))
}

export function enqueueMobilePublicLaunchFiles(files: File[]): void {
  if (!Array.isArray(files) || files.length === 0) return
  pendingLaunchFiles = [...pendingLaunchFiles, ...files]
  dispatchLaunchFilesReady(files)
}

export function consumePendingMobilePublicLaunchFiles(): File[] {
  if (pendingLaunchFiles.length === 0) return []
  const files = [...pendingLaunchFiles]
  pendingLaunchFiles = []
  return files
}

export function installMobilePublicLaunchQueue(): void {
  if (launchQueueInstalled || typeof window === 'undefined') return
  launchQueueInstalled = true

  const queue = (window as Window & { launchQueue?: LaunchQueueLike }).launchQueue
  if (!queue || typeof queue.setConsumer !== 'function') return

  queue.setConsumer(async (launchParams: LaunchParamsLike) => {
    const handles = Array.isArray(launchParams?.files) ? launchParams.files : []
    if (handles.length === 0) return

    const settled = await Promise.allSettled(handles.map(async (handle) => handle.getFile()))
    const files = settled.flatMap((result) => (result.status === 'fulfilled' ? [result.value] : []))
    enqueueMobilePublicLaunchFiles(files)
  })
}
