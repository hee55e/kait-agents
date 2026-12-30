type KeyboardEventLike = {
  key?: string
  keyCode?: number
  which?: number
  isComposing?: boolean
  nativeEvent?: {
    key?: string
    keyCode?: number
    which?: number
    isComposing?: boolean
  }
}

function toNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

/**
 * IME 조합 입력 여부를 브라우저/런타임별 편차까지 포함해 판별한다.
 * - Chromium/Electron 조합에서 `isComposing`이 false인데 keyCode=229로 들어오는 케이스 대응
 * - 일부 런타임의 `key === 'Process'` 케이스 대응
 */
export function isImeComposing(event: KeyboardEventLike): boolean {
  const native = event.nativeEvent
  const nativeComposing = Boolean(native?.isComposing)
  const eventComposing = Boolean(event.isComposing)
  const key = native?.key ?? event.key ?? ''
  const keyCode = toNumber(native?.keyCode) ?? toNumber(event.keyCode) ?? toNumber(event.which)

  return nativeComposing || eventComposing || key === 'Process' || keyCode === 229
}

