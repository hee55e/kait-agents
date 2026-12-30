// Pure helix math for the gallery spiral layout mode. No React, no DOM.

export interface SpiralGeometry {
  stepDeg: number
  radiusPx: number
  pitchPx: number
}

export const SPIRAL_STEP_DEG = 33
export const SPIRAL_MAX_MOUNTED_CARDS = 30
export const SPIRAL_DRAG_DEG_PER_PX = 0.22
export const SPIRAL_WHEEL_DEG_PER_DELTA = 0.05
export const SPIRAL_AUTO_ROTATE_DEG_PER_SEC = 2.6
export const SPIRAL_CLICK_DRAG_THRESHOLD_PX = 6
export const SPIRAL_INERTIA_DECAY_PER_SEC = 4
export const SPIRAL_MIN_INERTIA_DEG_PER_SEC = 2
export const SPIRAL_SNAP_EASE_PER_SEC = 8
/** 정면 판정 허용 각도 배율: |상대각| < stepDeg * 이 값 → 클릭 시 상세 열기 */
export const SPIRAL_OPEN_TOLERANCE_STEP_RATIO = 0.6
/** 비디오 인라인 재생 범위 배율: |상대각| < stepDeg * 이 값 → 재생 */
export const SPIRAL_VIDEO_PLAY_STEP_RATIO = 2.2

export function resolveSpiralGeometry(viewportWidth: number, viewportHeight: number): SpiralGeometry {
  const safeWidth = Number.isFinite(viewportWidth) && viewportWidth > 0 ? viewportWidth : 1024
  const safeHeight = Number.isFinite(viewportHeight) && viewportHeight > 0 ? viewportHeight : 720
  const radiusPx = Math.min(Math.max(safeWidth * 0.4, 260), 640)
  return {
    stepDeg: SPIRAL_STEP_DEG,
    radiusPx,
    // 나선이 화면 상하를 가로지르도록 한 바퀴 낙차를 뷰포트 높이 이상으로 잡는다.
    pitchPx: Math.max(radiusPx * 1.1, safeHeight * 1.15),
  }
}

export function clampSpiralRotation(rotationDeg: number, itemCount: number, stepDeg: number): number {
  if (itemCount <= 1) return 0
  const min = -(itemCount - 1) * stepDeg
  return Math.min(0, Math.max(min, rotationDeg))
}

export function normalizeSpiralAngle(angleDeg: number): number {
  return ((angleDeg % 360) + 540) % 360 - 180
}

export function getSpiralFrontIndex(rotationDeg: number, itemCount: number, stepDeg: number): number {
  if (itemCount <= 0) return 0
  const raw = Math.round(-rotationDeg / stepDeg)
  return Math.min(itemCount - 1, Math.max(0, raw))
}

export function getSpiralSnapRotation(index: number, stepDeg: number): number {
  return -index * stepDeg
}

export interface SpiralWindow {
  start: number
  end: number
}

export function getSpiralWindow(
  rotationDeg: number,
  itemCount: number,
  stepDeg: number,
  maxMounted = SPIRAL_MAX_MOUNTED_CARDS,
): SpiralWindow {
  if (itemCount <= maxMounted) return { start: 0, end: Math.max(0, itemCount) }
  const front = getSpiralFrontIndex(rotationDeg, itemCount, stepDeg)
  let start = front - Math.floor(maxMounted / 2)
  let end = start + maxMounted
  if (start < 0) {
    start = 0
    end = maxMounted
  }
  if (end > itemCount) {
    end = itemCount
    start = end - maxMounted
  }
  return { start, end }
}

export const SPIRAL_CARD_SLICE_COUNT = 8
export const SPIRAL_CARD_BEND_DEG = 26

export interface SpiralCardSlice {
  index: number
  /** 카드 폭 대비 슬라이스 중심의 수평 오프셋 (원통 호 위의 chord 좌표) */
  xFraction: number
  /** 카드 폭 대비 뒤로 물러나는 깊이 (원통을 감싸며 recede) */
  zFraction: number
  /** 원통 접선 각도 */
  rotateDeg: number
  widthFraction: number
  /** 이미지 스트립 정렬용: 카드 폭 대비 이미지 좌측 시프트 */
  imageOffsetFraction: number
  /**
   * 곡률 음영: 슬라이스 좌/우 경계의 알파. 이웃 슬라이스와 경계값이 일치하는
   * 조각별 그라디언트라 밴딩 없이 연속 falloff가 된다.
   */
  shadeStartAlpha: number
  shadeEndAlpha: number
}

/**
 * 카드를 원통 표면에 감아 `)` 형태의 연속 곡면을 만든다.
 * 슬라이스를 접는(fold) 게 아니라, 각 슬라이스를 반지름 W/bend 원통의
 * 호 위에 접선 방향으로 배치한다. 모든 값은 카드 폭 W의 비율이라
 * CSS 변수(--spiral-card-w)와 calc()로 그대로 조합된다.
 */
export function buildSpiralCardSlices(
  sliceCount = SPIRAL_CARD_SLICE_COUNT,
  bendDeg = SPIRAL_CARD_BEND_DEG,
): SpiralCardSlice[] {
  const count = Math.max(2, Math.floor(sliceCount))
  const bendRad = (Math.max(1, bendDeg) * Math.PI) / 180
  const radiusFraction = 1 / bendRad
  const widthFraction = 1 / count + 0.004
  const round = (value: number) => Math.round(value * 10000) / 10000
  const shadeAt = (fraction: number) => round(Math.pow(Math.abs(fraction) * 2, 2) * 0.22)
  return Array.from({ length: count }, (_, index) => {
    const centerFraction = (index + 0.5) / count - 0.5
    const angleRad = bendRad * centerFraction
    return {
      index,
      xFraction: round(radiusFraction * Math.sin(angleRad)),
      zFraction: round(-radiusFraction * (1 - Math.cos(angleRad))),
      rotateDeg: round((angleRad * 180) / Math.PI),
      widthFraction: round(widthFraction),
      imageOffsetFraction: round((index + 0.5) / count - widthFraction / 2),
      shadeStartAlpha: shadeAt(index / count - 0.5),
      shadeEndAlpha: shadeAt((index + 1) / count - 0.5),
    }
  })
}

/** 원거리 카드 블러/채도 버킷. 프레임마다 값이 아니라 버킷 경계에서만 스타일이 바뀐다. */
export type SpiralDepthBucket = 'near' | 'mid' | 'far'

export function getSpiralDepthBucket(relativeDeg: number): SpiralDepthBucket {
  const abs = Math.abs(relativeDeg)
  if (abs < 55) return 'near'
  if (abs < 110) return 'mid'
  return 'far'
}

export interface SpiralCardPose {
  angleDeg: number
  relativeDeg: number
  transform: string
  opacity: number
  isFront: boolean
}

export function getSpiralCardPose(index: number, rotationDeg: number, geometry: SpiralGeometry): SpiralCardPose {
  const angleDeg = index * geometry.stepDeg + rotationDeg
  const yPx = (angleDeg / 360) * geometry.pitchPx
  const relativeDeg = normalizeSpiralAngle(angleDeg)
  const facing = Math.cos((relativeDeg * Math.PI) / 180)
  const opacity = 0.24 + 0.76 * Math.max(0, (facing + 1) / 2)
  return {
    angleDeg,
    relativeDeg,
    transform: `rotateY(${angleDeg}deg) translateZ(${geometry.radiusPx}px) translateY(${yPx}px)`,
    opacity: Math.round(opacity * 1000) / 1000,
    isFront: Math.abs(relativeDeg) < geometry.stepDeg / 2,
  }
}
