const PATCH_FLAG = '__kait_safe_dialog_patch_installed__'

interface ConfirmSyncResult {
  success?: boolean
  confirmed?: boolean
}

interface AlertSyncResult {
  success?: boolean
  acknowledged?: boolean
}

interface ElectronDialogBridge {
  confirmSync: (options?: {
    title?: string
    message?: string
    detail?: string
    confirmText?: string
    cancelText?: string
    noLink?: boolean
  }) => ConfirmSyncResult
  alertSync: (options?: {
    title?: string
    message?: string
    detail?: string
    buttonText?: string
    noLink?: boolean
  }) => AlertSyncResult
}

type PatchWindow = Window & {
  [PATCH_FLAG]?: boolean
}

function text(value: unknown, fallback = ''): string {
  if (typeof value === 'string') return value
  if (value == null) return fallback
  return String(value)
}

function patchBlockingDialogs(): void {
  const patchWindow = window as PatchWindow
  if (patchWindow[PATCH_FLAG]) return

  const desktopApi = window.kaitDesktop
  const bridge = (desktopApi as unknown as { systemDialog?: ElectronDialogBridge } | undefined)?.systemDialog
  const nativeConfirm = window.confirm.bind(window)
  const nativeAlert = window.alert.bind(window)

  const hasBridge = Boolean(bridge?.confirmSync && bridge?.alertSync)
  if (!hasBridge && !desktopApi?.isElectron) return

  const safeConfirm: Window['confirm'] = (message?: string) => {
    if (bridge?.confirmSync) {
      try {
        const result = bridge.confirmSync({
          title: 'KAIT',
          message: text(message, ''),
          confirmText: 'Confirm',
          cancelText: 'Cancel',
        })
        if (typeof result?.confirmed === 'boolean') return result.confirmed
      } catch (error) {
        console.warn('[safeBlockingDialogs] confirmSync failed, fallback to native confirm', error)
      }
    }
    return nativeConfirm(message)
  }

  const safeAlert: Window['alert'] = (message?: unknown) => {
    if (bridge?.alertSync) {
      try {
        bridge.alertSync({
          title: 'KAIT',
          message: text(message, ''),
          buttonText: 'OK',
        })
        return
      } catch (error) {
        console.warn('[safeBlockingDialogs] alertSync failed, fallback to native alert', error)
      }
    }
    nativeAlert(message)
  }

  Object.defineProperty(window, 'confirm', {
    value: safeConfirm,
    configurable: true,
    writable: true,
  })
  Object.defineProperty(window, 'alert', {
    value: safeAlert,
    configurable: true,
    writable: true,
  })

  patchWindow[PATCH_FLAG] = true
}

patchBlockingDialogs()

export {}
