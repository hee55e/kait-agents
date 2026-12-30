import { memo, useEffect, useRef } from 'react'
import { FALLBACK_COLORS, getCSSVariables, parseOKLCH, toOKLCHString } from '../../hooks/useThemeVariables'
import {
  generateShape,
  getShapeMorphProfile,
  getShuffledShapeSequence,
  type ShapeType,
} from './WelcomeGraphShapes'
import type { WelcomeGraphActor, WelcomeGraphScene } from './WelcomeGraphScene'

interface WelcomeGraphCanvasProps {
  className?: string
  isActive?: boolean
  scene?: WelcomeGraphScene
}

type NodeTier = 'hub' | 'relay' | 'leaf'
type MorphState = 'idle' | 'morphing' | 'holding' | 'dispersing'

interface Palette {
  accent: string
  accentHover: string
  accentMuted: string
  text: string
}

interface GraphNode {
  x: number
  y: number
  z: number // Depth for pseudo-3D parallax (0: far, 1: near)
  vx: number
  vy: number
  ax: number
  ay: number
  radius: number
  mass: number
  tier: NodeTier
  pulsePhase: number
  pulseInterval: number
  pulseTimer: number
  pulseAlpha: number
  pulseStrength: number
  glowIntensity: number
  glowDir: number
  glowFloor: number
  glowCeil: number
  glowVelocity: number
  speedLimit: number
  haloBias: number
  perspectiveBias: number
  specularBias: number
  clickFlash: number
  orbitAngle: number
  orbitRadius: number
  orbitHub: number
  orbitSpeed: number
  driftAngle: number
  driftTurn: number
  driftStrength: number
  anchorX: number
  anchorY: number
  targetX: number
  targetY: number
  targetZ: number
  oscPhaseX: number
  oscPhaseY: number
  oscSpeedX: number
  oscSpeedY: number
  awaitCharge: number // For "await" workflow metaphor
}

interface Packet {
  fromIdx: number
  toIdx: number
  t: number
  speed: number
  alpha: number
  size: number
  type: 'parallel' | 'conditional' | 'await'
}

interface ClickRipple {
  x: number
  y: number
  radius: number
  velocity: number
  alpha: number
  intensity: number
  life: number
  sourceNode: number
}

const MAX_DPR = 1.5
const TARGET_FRAME_INTERVAL_MS = 1000 / 30
const CANVAS_BOOT_IDLE_TIMEOUT_MS = 700
const MOUSE_SAMPLE_INTERVAL_MS = 32
const FALLBACK_ACCENT = FALLBACK_COLORS.accentPrimary
const FALLBACK_ACCENT_HOVER = 'oklch(0.565 0.225 250)'
const FALLBACK_ACCENT_MUTED = 'oklch(0.625 0.215 250 / 0.15)'
const FALLBACK_TEXT_DARK = 'rgb(248, 250, 252)'
const FALLBACK_TEXT_LIGHT = 'rgb(15, 23, 42)'

function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value))
}

function lerp(start: number, end: number, amount: number): number {
  return start + (end - start) * amount
}

function easeInOutCubic(value: number): number {
  const clamped = clamp(value, 0, 1)
  return clamped < 0.5
    ? 4 * clamped * clamped * clamped
    : 1 - Math.pow(-2 * clamped + 2, 3) / 2
}

function withAlpha(color: string, alpha: number): string {
  const normalizedAlpha = clamp(alpha, 0, 1)
  const parsedOKLCH = parseOKLCH(color)
  if (parsedOKLCH) {
    return toOKLCHString({ ...parsedOKLCH, a: normalizedAlpha })
  }

  const rgbMatch = color.match(/rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)/i)
  if (rgbMatch) {
    return `rgba(${rgbMatch[1]}, ${rgbMatch[2]}, ${rgbMatch[3]}, ${normalizedAlpha.toFixed(3)})`
  }

  const hex = color.trim().replace('#', '')
  if ([3, 6].includes(hex.length)) {
    const resolved = hex.length === 3
      ? hex.split('').map((char) => char + char).join('')
      : hex
    const r = parseInt(resolved.slice(0, 2), 16)
    const g = parseInt(resolved.slice(2, 4), 16)
    const b = parseInt(resolved.slice(4, 6), 16)
    return `rgba(${r}, ${g}, ${b}, ${normalizedAlpha.toFixed(3)})`
  }

  return color
}

const resolveNodeCount = (width: number): number => {
  if (width < 560) return 18
  if (width < 760) return 26
  if (width < 960) return 34
  return 42
}

const resolveEdgeDist = (width: number): number => {
  if (width < 560) return 128
  if (width < 760) return 148
  if (width < 960) return 168
  return 188
}

function createSeededRandom(seed: number): () => number {
  let value = seed >>> 0
  return () => {
    value += 0x6d2b79f5
    let next = value
    next = Math.imul(next ^ (next >>> 15), next | 1)
    next ^= next + Math.imul(next ^ (next >>> 7), next | 61)
    return ((next ^ (next >>> 14)) >>> 0) / 4294967296
  }
}

interface ActorAnchor {
  actor: WelcomeGraphActor
  x: number
  y: number
}

function buildActorAnchors(width: number, height: number, actors: WelcomeGraphActor[], collaborationLevel: number): ActorAnchor[] {
  const centerX = width / 2
  const centerY = height / 2
  const baseRadius = Math.min(width, height) * (0.22 + collaborationLevel * 0.07)

  return actors.map((actor, index) => {
    const random = createSeededRandom(actor.identity.signatureSeed)
    const angle = (index / Math.max(actors.length, 1)) * Math.PI * 2 + (random() - 0.5) * 0.42
    const radiusScale = actor.selected ? 0.54 : actor.formation.collaborative ? 0.9 : 1.04
    const ellipseX = actor.topology.primaryMode === 'linear' ? 1.24 : actor.topology.primaryMode === 'routing' ? 1.08 : 1
    const ellipseY = actor.topology.primaryMode === 'linear' ? 0.62 : actor.topology.primaryMode === 'cyclic' ? 1.08 : 0.9

    return {
      actor,
      x: centerX + Math.cos(angle) * baseRadius * radiusScale * ellipseX,
      y: centerY + Math.sin(angle) * baseRadius * radiusScale * ellipseY,
    }
  })
}

function createNodes(width: number, height: number, count: number, scene?: WelcomeGraphScene): GraphNode[] {
  const hubCount = Math.max(3, Math.floor(count * 0.11))
  const relayCount = Math.floor(count * 0.28)
  const nodes: GraphNode[] = []
  const actors = scene?.actors || []
  const anchoredActors = buildActorAnchors(
    width,
    height,
    actors.slice(0, Math.min(hubCount, actors.length)),
    scene?.collaborationLevel ?? 0,
  )

  for (let index = 0; index < count; index += 1) {
    let tier: NodeTier
    let radius: number
    let mass: number
    let z: number

    // Fractal / Galactic distribution ratios
    if (index < hubCount) {
      tier = 'hub'
      radius = 4 + Math.random() * 1.7
      mass = 6.5
      z = 0.7 + Math.random() * 0.3 // Hubs are closer (bright stars)
    } else if (index < hubCount + relayCount) {
      tier = 'relay'
      radius = 2.2 + Math.random() * 1
      mass = 2.7
      z = 0.4 + Math.random() * 0.4 // Relays are mid
    } else {
      tier = 'leaf'
      radius = 1.1 + Math.random() * 1.15
      mass = 1
      z = 0.1 + Math.random() * 0.4 // Leaves are far dust
    }

    const actorAnchor = anchoredActors.length > 0
      ? anchoredActors[index % anchoredActors.length]
      : null
    const actor = actorAnchor?.actor ?? null
    const random = actor
      ? createSeededRandom(actor.identity.signatureSeed + index * 37 + tier.charCodeAt(0))
      : Math.random

    let x: number
    let y: number
    let angle: number

    if (actorAnchor) {
      const baseAngle = (index / Math.max(count, 1)) * Math.PI * 2
      const jitterAngle = (random() - 0.5) * Math.PI * 0.35
      const spread = Math.min(width, height) * (tier === 'hub' ? 0.02 : tier === 'relay' ? 0.14 : 0.24) * actor!.clusterWeight
      angle = baseAngle + jitterAngle

      if (tier === 'hub') {
        x = actorAnchor.x + (random() - 0.5) * spread
        y = actorAnchor.y + (random() - 0.5) * spread
        z = clamp(0.66 + actor!.performanceScale * 0.08 + (random() - 0.5) * 0.08, 0.46, 0.96)
        radius *= actor!.performanceScale
        mass *= actor!.performanceScale
      } else {
        switch (actor!.topology.primaryMode) {
          case 'linear': {
            const lane = (random() - 0.5) * spread * 3.2
            x = actorAnchor.x + lane
            y = actorAnchor.y + (random() - 0.5) * spread * 0.8
            break
          }
          case 'parallel':
          case 'mesh': {
            const branchAngle = angle + (tier === 'relay' ? random() * 0.8 : random() * 1.6)
            const branchRadius = spread * (tier === 'relay' ? 0.9 : 1.6) * Math.sqrt(random())
            x = actorAnchor.x + Math.cos(branchAngle) * branchRadius
            y = actorAnchor.y + Math.sin(branchAngle) * branchRadius
            break
          }
          case 'cyclic':
          case 'await': {
            const ringRadius = spread * (tier === 'relay' ? 1.1 : 1.8)
            x = actorAnchor.x + Math.cos(angle) * ringRadius
            y = actorAnchor.y + Math.sin(angle) * ringRadius * 0.78
            break
          }
          case 'routing':
          case 'selective':
          case 'conditional': {
            const fanAngle = angle * 0.55 + (random() - 0.5) * 0.45
            const fanRadius = spread * (tier === 'relay' ? 1.1 : 1.8) * (0.6 + random() * 0.7)
            x = actorAnchor.x + Math.cos(fanAngle) * fanRadius
            y = actorAnchor.y + Math.sin(fanAngle) * fanRadius * 1.18
            break
          }
          default: {
            const radiusRatio = Math.pow(random(), 1.5)
            const clusterRadius = spread * (tier === 'relay' ? 1.1 : 1.8) * radiusRatio
            x = actorAnchor.x + Math.cos(angle) * clusterRadius
            y = actorAnchor.y + Math.sin(angle) * clusterRadius
            break
          }
        }
        z = clamp(
          z + actor!.performanceScale * 0.04 + (tier === 'relay' ? 0.06 : 0) + (random() - 0.5) * 0.14,
          0.08,
          0.94,
        )
      }
    } else {
      // Galactic Spiral Distribution
      const radiusRatio = Math.pow(Math.random(), 1.8)
      const maxDist = Math.max(width, height) * 0.55
      const dist = radiusRatio * maxDist
      const spiralArms = 3
      const baseArmAngle = Math.floor(Math.random() * spiralArms) * ((Math.PI * 2) / spiralArms)
      const angleOffset = radiusRatio * Math.PI * 2.5
      const scatter = (Math.random() - 0.5) * (0.5 + radiusRatio * 1.5)
      angle = baseArmAngle + angleOffset + scatter
      x = width / 2 + Math.cos(angle) * dist
      y = height / 2 + Math.sin(angle) * dist
    }

    const speed = (tier === 'hub' ? 0.02 : tier === 'relay' ? 0.05 : 0.08) / (actor?.latencyScale ?? 1)
    const glowFloor = tier === 'hub'
      ? 0.28 + (actor?.runtime.status === 'streaming' ? 0.08 : 0) + random() * 0.16
      : 0.18 + random() * 0.18
    const glowCeil = tier === 'hub'
      ? 0.92 + (actor?.selected ? 0.06 : 0) + random() * 0.08
      : 0.68 + random() * 0.24

    nodes.push({
      x,
      y,
      z,
      vx: Math.cos(angle) * speed,
      vy: Math.sin(angle) * speed,
      ax: 0,
      ay: 0,
      radius,
      mass,
      tier,
      pulsePhase: 0,
      pulseInterval: Math.max(
        90,
        Math.round(
          (tier === 'hub' ? 180 + random() * 120 : 260 + random() * 160) * (actor?.latencyScale ?? 1)
        ),
      ),
      pulseTimer: Math.floor(random() * 300),
      pulseAlpha: 0,
      pulseStrength: 0.82 + random() * 0.42 + (actor?.performanceScale ?? 1) * 0.06,
      glowIntensity: glowFloor + random() * (glowCeil - glowFloor),
      glowDir: random() > 0.5 ? 1 : -1,
      glowFloor,
      glowCeil,
      glowVelocity: 0.003 + random() * 0.009,
      speedLimit: (
        (tier === 'hub' ? 0.34 : tier === 'relay' ? 0.48 : 0.58) +
        random() * (tier === 'hub' ? 0.12 : tier === 'relay' ? 0.18 : 0.24)
      ) / (actor?.latencyScale ?? 1),
      haloBias: 0.86 + random() * 0.34 + (actor?.clusterWeight ?? 1) * 0.04,
      perspectiveBias: -0.035 + random() * 0.07,
      specularBias: 0.82 + random() * 0.44 + (actor?.selected ? 0.08 : 0),
      clickFlash: 0,
      orbitAngle: random() * Math.PI * 2,
      orbitRadius: 0,
      orbitHub: -1,
      orbitSpeed: 0,
      driftAngle: angle,
      driftTurn: 0,
      driftStrength: (tier === 'hub' ? 0.005 : tier === 'relay' ? 0.008 : 0.012) * (actor?.clusterWeight ?? 1),
      anchorX: x,
      anchorY: y,
      targetX: x,
      targetY: y,
      targetZ: z,
      oscPhaseX: random() * Math.PI * 2,
      oscPhaseY: random() * Math.PI * 2,
      oscSpeedX: 0.2 + random() * 0.4,
      oscSpeedY: 0.2 + random() * 0.4,
      awaitCharge: 0,
    })
  }

  return nodes
}

type CanvasMountFactory = () => void | (() => void)

type IdleCallbackHandle = number

interface IdleCallbackOptionsLike {
  timeout?: number
}

interface IdleCallbackTarget {
  requestIdleCallback?: (callback: () => void, options?: IdleCallbackOptionsLike) => IdleCallbackHandle
  cancelIdleCallback?: (handle: IdleCallbackHandle) => void
}

function scheduleWelcomeCanvasMount(mount: CanvasMountFactory): () => void {
  if (typeof window === 'undefined') return () => undefined

  let cancelled = false
  let cleanup: void | (() => void)
  let frameHandle: number | null = null
  let timeoutHandle: number | null = null
  let idleHandle: IdleCallbackHandle | null = null
  const idleWindow = window as IdleCallbackTarget

  const runMount = () => {
    frameHandle = null
    timeoutHandle = null
    idleHandle = null
    if (cancelled) return
    cleanup = mount()
  }

  frameHandle = window.requestAnimationFrame(() => {
    if (cancelled) return
    if (typeof idleWindow.requestIdleCallback === 'function') {
      idleHandle = idleWindow.requestIdleCallback(runMount, { timeout: CANVAS_BOOT_IDLE_TIMEOUT_MS })
      return
    }
    timeoutHandle = window.setTimeout(runMount, CANVAS_BOOT_IDLE_TIMEOUT_MS)
  })

  return () => {
    cancelled = true
    if (frameHandle !== null) {
      window.cancelAnimationFrame(frameHandle)
      frameHandle = null
    }
    if (idleHandle !== null && typeof idleWindow.cancelIdleCallback === 'function') {
      idleWindow.cancelIdleCallback(idleHandle)
      idleHandle = null
    }
    if (timeoutHandle !== null) {
      window.clearTimeout(timeoutHandle)
      timeoutHandle = null
    }
    cleanup?.()
  }
}

function spawnPacket(fromIdx: number, toIdx: number, type: Packet['type'] = 'conditional'): Packet {
  let speed = 0.003 + Math.random() * 0.002
  let size = 1.5 + Math.random() * 1.2
  
  if (type === 'parallel') {
    speed *= 1.2
    size *= 0.8
  } else if (type === 'await') {
    speed *= 0.8
    size *= 1.4
  }

  return {
    fromIdx,
    toIdx,
    t: 0,
    speed,
    alpha: 0.65,
    size,
    type,
  }
}

const WelcomeGraphCanvas = memo(function WelcomeGraphCanvas({
  className,
  isActive = true,
  scene,
}: WelcomeGraphCanvasProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const sceneRef = useRef<WelcomeGraphScene | undefined>(scene)

  sceneRef.current = scene

  useEffect(() => scheduleWelcomeCanvasMount(() => {
    const canvas = canvasRef.current
    const host = canvas?.parentElement
    const scrollRoot = host?.parentElement
    if (!canvas || !host || !scrollRoot) return

    const ctx = canvas.getContext('2d')
    if (!ctx) return

    let width = 1
    let height = 1
    let dpr = 1
    let edgeDist = 180
    let isLight = false
    let nodes: GraphNode[] = []
    let packets: Packet[] = []
    let clickRipples: ClickRipple[] = []
    let raf = 0
    let running = false
    let disposed = false
    let documentVisible = typeof document === 'undefined' ? true : !document.hidden
    let viewportVisible = true
    let palette: Palette = {
      accent: FALLBACK_ACCENT,
      accentHover: FALLBACK_ACCENT_HOVER,
      accentMuted: FALLBACK_ACCENT_MUTED,
      text: FALLBACK_TEXT_DARK,
    }

    let mouseX = width / 2
    let mouseY = height / 2
    let currentEffMouseX = width / 2
    let currentEffMouseY = height / 2
    let mouseActive = false
    let tick = 0
    let morphTimer = 0
    let morphState: MorphState = 'idle'
    let currentShapeIdx = 0
    let activeShape: ShapeType | null = null
    let currentPhaseDuration = 900 + Math.random() * 600 // Initial idle duration
    let appliedSceneSignature = sceneRef.current?.signature ?? ''
    let lastFrameTime = 0
    let lastMouseSampleTime = 0
    let shapeSequence = sceneRef.current?.shapeSequence?.length ? [...sceneRef.current.shapeSequence] : getShuffledShapeSequence()

    const getMorphProgress = () => clamp(morphTimer / Math.max(currentPhaseDuration, 1), 0, 1)
    const getMorphBlend = () => {
      const progress = easeInOutCubic(getMorphProgress())
      if (morphState === 'morphing') return progress
      if (morphState === 'holding') return 1
      if (morphState === 'dispersing') return 1 - progress
      return 0
    }
    const isShapeMorphActive = () => getMorphBlend() > 0.001
    const getActiveMorphProfile = () => (
      activeShape && isShapeMorphActive()
        ? getShapeMorphProfile(activeShape)
        : null
    )
    const blendShapeValue = (target: number, fallback = 1) => lerp(fallback, target, getMorphBlend())
    const getConnectionDist = () => edgeDist * blendShapeValue(getActiveMorphProfile()?.edgeDistanceScale ?? 1)
    const getHubHaloScale = () => blendShapeValue(getActiveMorphProfile()?.hubHaloScale ?? 1)
    const getHubLinkScale = () => blendShapeValue(getActiveMorphProfile()?.hubLinkScale ?? 1)
    const getHoldMotionScale = () => (
      morphState === 'holding'
        ? getActiveMorphProfile()?.holdMotionScale ?? 1
        : 1
    )
    const getPacketSpawnScale = () => (
      morphState === 'holding'
        ? getActiveMorphProfile()?.packetSpawnScale ?? 1
        : 1
    )

    const assignShapeTargets = (shapeType: ShapeType) => {
      activeShape = shapeType
      const targets = generateShape(shapeType, nodes.length, width, height)
      for (let index = 0; index < nodes.length; index += 1) {
        nodes[index].targetX = targets[index].x
        nodes[index].targetY = targets[index].y
        nodes[index].targetZ = targets[index].z
      }
    }

    const reconcileSceneNodes = (nextScene?: WelcomeGraphScene) => {
      if (nodes.length === 0) return

      const templateNodes = createNodes(width, height, nodes.length, nextScene)
      for (let index = 0; index < nodes.length; index += 1) {
        const node = nodes[index]
        const template = templateNodes[index]
        if (!template) continue

        node.radius = lerp(node.radius, template.radius, 0.3)
        node.mass = lerp(node.mass, template.mass, 0.3)
        node.anchorX = template.anchorX
        node.anchorY = template.anchorY
        if (!isShapeMorphActive()) {
          node.targetX = template.targetX
          node.targetY = template.targetY
          node.targetZ = template.targetZ
        }
        node.pulseInterval = template.pulseInterval
        node.pulseStrength = lerp(node.pulseStrength, template.pulseStrength, 0.32)
        node.glowFloor = template.glowFloor
        node.glowCeil = template.glowCeil
        node.glowVelocity = template.glowVelocity
        node.glowIntensity = clamp(node.glowIntensity, node.glowFloor, node.glowCeil)
        node.speedLimit = template.speedLimit
        node.haloBias = template.haloBias
        node.perspectiveBias = template.perspectiveBias
        node.specularBias = template.specularBias
        node.driftStrength = template.driftStrength
        node.oscSpeedX = template.oscSpeedX
        node.oscSpeedY = template.oscSpeedY
      }
    }

    const syncScene = (forceRebuild = false) => {
      const nextScene = sceneRef.current
      const nextSignature = nextScene?.signature ?? ''
      if (!forceRebuild && nextSignature === appliedSceneSignature) return

      appliedSceneSignature = nextSignature
      shapeSequence = nextScene?.shapeSequence?.length ? [...nextScene.shapeSequence] : getShuffledShapeSequence()
      if (shapeSequence.length === 0) {
        shapeSequence = getShuffledShapeSequence()
      }
      currentShapeIdx %= Math.max(shapeSequence.length, 1)

      if (width <= 1 || height <= 1) return

      if (forceRebuild || nodes.length === 0) {
        nodes = createNodes(width, height, resolveNodeCount(width), nextScene)
        packets = []
        clickRipples = []
        if (activeShape && isShapeMorphActive()) {
          assignShapeTargets(activeShape)
        }
        return
      }

      reconcileSceneNodes(nextScene)
    }

    const accentProbe = document.createElement('span')
    const accentHoverProbe = document.createElement('span')
    const accentMutedProbe = document.createElement('span')
    const textProbe = document.createElement('span')

    for (const probe of [accentProbe, accentHoverProbe, accentMutedProbe, textProbe]) {
      probe.setAttribute('aria-hidden', 'true')
      Object.assign(probe.style, {
        position: 'absolute',
        width: '1px',
        height: '1px',
        opacity: '0',
        pointerEvents: 'none',
        overflow: 'hidden',
      })
      host.appendChild(probe)
    }

    accentProbe.style.backgroundColor = 'var(--accent-primary)'
    accentHoverProbe.style.backgroundColor = 'var(--accent-primary-hover)'
    accentMutedProbe.style.backgroundColor = 'var(--accent-primary-muted)'
    textProbe.style.color = 'var(--text-primary)'

    const content = scrollRoot.querySelector('.welcome-view__content')

    const resize = () => {
      const bounds = host.getBoundingClientRect()
      const contentHeight = content instanceof HTMLElement
        ? Math.max(content.scrollHeight, content.getBoundingClientRect().height)
        : 0
      const scrollHeight = Math.max(scrollRoot.clientHeight, contentHeight)
      const nextWidth = Math.max(1, Math.floor(bounds.width))
      const nextHeight = Math.max(1, Math.floor(scrollHeight))
      const nextDpr = Math.min(window.devicePixelRatio || 1, MAX_DPR)
      const nextCanvasWidth = Math.floor(nextWidth * nextDpr)
      const nextCanvasHeight = Math.floor(nextHeight * nextDpr)
      const nextEdgeDist = resolveEdgeDist(nextWidth)
      const nextNodeCount = resolveNodeCount(nextWidth)
      const sizeChanged =
        width !== nextWidth ||
        height !== nextHeight ||
        dpr !== nextDpr ||
        canvas.width !== nextCanvasWidth ||
        canvas.height !== nextCanvasHeight
      const shouldRebuildNodes =
        nodes.length === 0 ||
        width <= 1 ||
        height <= 1 ||
        nodes.length !== nextNodeCount

      if (shouldRebuildNodes) {
        width = nextWidth
        height = nextHeight
        dpr = nextDpr
        edgeDist = nextEdgeDist
      } else {
        const scaleX = nextWidth / Math.max(width, 1)
        const scaleY = nextHeight / Math.max(height, 1)
        for (const node of nodes) {
          node.x *= scaleX
          node.y *= scaleY
          node.anchorX *= scaleX
          node.anchorY *= scaleY
          node.targetX *= scaleX
          node.targetY *= scaleY
        }
        for (const ripple of clickRipples) {
          ripple.x *= scaleX
          ripple.y *= scaleY
        }
        mouseX *= scaleX
        mouseY *= scaleY
        currentEffMouseX *= scaleX
        currentEffMouseY *= scaleY
        width = nextWidth
        height = nextHeight
        dpr = nextDpr
        edgeDist = nextEdgeDist
        if (activeShape && isShapeMorphActive()) {
          assignShapeTargets(activeShape)
        }
      }

      if (sizeChanged) {
        host.style.bottom = 'auto'
        host.style.height = `${nextHeight}px`
        canvas.width = nextCanvasWidth
        canvas.height = nextCanvasHeight
        canvas.style.width = `${nextWidth}px`
        canvas.style.height = `${nextHeight}px`
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
      }

      syncScene(shouldRebuildNodes)
      if (sizeChanged && nodes.length > 0) {
        draw()
      }
    }

    const refreshPalette = () => {
      const root = document.documentElement
      isLight = root.getAttribute('data-theme') === 'light' || root.classList.contains('light')
      const fallbackVars = getCSSVariables({
        '--accent-primary': FALLBACK_ACCENT,
        '--accent-primary-hover': FALLBACK_ACCENT_HOVER,
        '--accent-primary-muted': FALLBACK_ACCENT_MUTED,
        '--text-primary': isLight ? FALLBACK_TEXT_LIGHT : FALLBACK_TEXT_DARK,
      })
      palette = {
        accent: getComputedStyle(accentProbe).backgroundColor || fallbackVars['--accent-primary'],
        accentHover: getComputedStyle(accentHoverProbe).backgroundColor || fallbackVars['--accent-primary-hover'],
        accentMuted: getComputedStyle(accentMutedProbe).backgroundColor || fallbackVars['--accent-primary-muted'],
        text: getComputedStyle(textProbe).color || fallbackVars['--text-primary'],
      }
    }

    const shouldAnimate = () => isActive && documentVisible && viewportVisible

    const onMouseMove = (event: MouseEvent) => {
      mouseActive = true
      const now = typeof performance !== 'undefined' ? performance.now() : Date.now()
      if (now - lastMouseSampleTime < MOUSE_SAMPLE_INTERVAL_MS) return
      lastMouseSampleTime = now
      const rect = canvas.getBoundingClientRect()
      mouseX = event.clientX - rect.left
      mouseY = event.clientY - rect.top
    }

    const onMouseLeave = () => {
      mouseActive = false
    }

    const onCanvasClick = (event: MouseEvent) => {
      const rect = canvas.getBoundingClientRect()
      const clickX = event.clientX - rect.left
      const clickY = event.clientY - rect.top
      let sourceNode = -1
      let bestDist = Infinity

      for (let index = 0; index < nodes.length; index += 1) {
        const node = nodes[index]
        const dx = clickX - node.x
        const dy = clickY - node.y
        const dist = Math.sqrt(dx * dx + dy * dy)
        if (dist < bestDist) {
          bestDist = dist
          sourceNode = index
        }
      }

      const useNodeAnchor = sourceNode >= 0 && bestDist < 90
      const rippleX = useNodeAnchor ? nodes[sourceNode].x : clickX
      const rippleY = useNodeAnchor ? nodes[sourceNode].y : clickY

      clickRipples.push({
        x: rippleX,
        y: rippleY,
        radius: 10,
        velocity: 4.5 + Math.random() * 2.2,
        alpha: 0.9,
        intensity: 0.85 + Math.random() * 0.45,
        life: 0,
        sourceNode,
      })

      if (!useNodeAnchor) return

      const node = nodes[sourceNode]
      node.clickFlash = 1
      node.pulsePhase = 0
      node.pulseAlpha = 1
      node.glowIntensity = Math.min(node.glowCeil, node.glowIntensity + 0.18)

      const neighborCandidates: Array<{ index: number; dist: number }> = []
      const connectionDist = getConnectionDist()
      for (let index = 0; index < nodes.length; index += 1) {
        if (index === sourceNode) continue
        const dx = node.x - nodes[index].x
        const dy = node.y - nodes[index].y
        const dist = Math.sqrt(dx * dx + dy * dy)
        if (dist < connectionDist * 0.95) {
          neighborCandidates.push({ index, dist })
        }
      }

      neighborCandidates
        .sort((left, right) => left.dist - right.dist)
        .slice(0, 3)
        .forEach(({ index }) => {
          if (packets.length < 28) {
            packets.push(spawnPacket(sourceNode, index, 'parallel'))
          }
        })
    }

    host.addEventListener('mousemove', onMouseMove)
    host.addEventListener('mouseleave', onMouseLeave)
    canvas.addEventListener('click', onCanvasClick)

    const DAMPING = 0.985
    const REPULSION = 25
    const MOUSE_ATTRACT = 6000
    const MOUSE_RADIUS = 280
    const BORDER_PADDING = 80
    const BORDER_BOUNCE = 0.3
    const ANCHOR_PULL = 0.00002
    const HUB_PULL = 0.00002

    const physicsStep = () => {
      syncScene()
      tick += 0.015
      morphTimer += 1

      for (const node of nodes) {
        node.ax = 0
        node.ay = 0
      }

      // State Machine for Morphing (Randomized magical cycles)
      if (morphState === 'idle' && morphTimer > currentPhaseDuration) {
        morphState = 'morphing'
        morphTimer = 0
        currentPhaseDuration = 200 + Math.random() * 150 // Morphing takes 3~5 seconds

        const shapeType = shapeSequence[currentShapeIdx % shapeSequence.length]
        currentShapeIdx += 1
        assignShapeTargets(shapeType)
      } else if (morphState === 'morphing' && morphTimer > currentPhaseDuration) {
        morphState = 'holding'
        morphTimer = 0
        currentPhaseDuration = 300 + Math.random() * 300 // Holding takes 5~10 seconds
      } else if (morphState === 'holding' && morphTimer > currentPhaseDuration) {
        morphState = 'dispersing'
        morphTimer = 0
        currentPhaseDuration = 150 + Math.random() * 100 // Dispersing takes 2.5~4 seconds
        
        // Pick new random anchors for idle state, spreading much wider (beyond screen)
        for (const node of nodes) {
          node.anchorX = width * (-0.1 + Math.random() * 1.2)
          node.anchorY = height * (-0.1 + Math.random() * 1.2)
          node.targetZ = node.tier === 'hub' ? (0.7 + Math.random() * 0.3) : node.tier === 'relay' ? (0.4 + Math.random() * 0.4) : (0.1 + Math.random() * 0.4)
        }
      } else if (morphState === 'dispersing' && morphTimer > currentPhaseDuration) {
        morphState = 'idle'
        morphTimer = 0
        currentPhaseDuration = 800 + Math.random() * 1000 // Idle for 13~30 seconds
        activeShape = null
      }

      for (let i = 0; i < nodes.length; i += 1) {
        const a = nodes[i]
        for (let j = i + 1; j < nodes.length; j += 1) {
          const b = nodes[j]
          const dx = a.x - b.x
          const dy = a.y - b.y
          const dist2 = dx * dx + dy * dy
          if (dist2 < 1) continue
          const dist = Math.sqrt(dist2)
          const minDist = (a.radius + b.radius) * 6.5
          if (dist > minDist * 3.1) continue

          const force = REPULSION / (dist2 * Math.min(a.mass, b.mass))
          // When morphing/holding, reduce repulsion to allow dense clustering
          const fMult = (morphState === 'holding' || morphState === 'morphing') ? 0.1 : 1
          const fx = (dx / dist) * force * fMult
          const fy = (dy / dist) * force * fMult
          a.ax += fx / a.mass
          a.ay += fy / a.mass
          b.ax -= fx / b.mass
          b.ay -= fy / b.mass
        }
      }

      for (const node of nodes) {
        // Fluid Oscillation
        const depthSpeed = 0.4 + node.z * 0.6
        const oscX = Math.cos(tick * node.oscSpeedX + node.oscPhaseX) * node.driftStrength * depthSpeed
        const oscY = Math.sin(tick * node.oscSpeedY + node.oscPhaseY) * node.driftStrength * depthSpeed
        
        if (morphState === 'idle' || morphState === 'dispersing') {
          node.ax += oscX
          node.ay += oscY
          
          // Gentle pull back to anchor
          node.ax += (node.anchorX - node.x) * ANCHOR_PULL
          node.ay += (node.anchorY - node.y) * ANCHOR_PULL

          // Return to idle Z gradually
          node.z += (node.targetZ - node.z) * 0.005

        } else {
          // Morphing & Holding: Spring toward target shape
          const springForce = morphState === 'morphing' ? 0.002 : 0.004
          const dampingMorph = 0.94 // More friction during morph to snap into place
          const holdMotionScale = getHoldMotionScale()
          
          node.ax += (node.targetX - node.x) * springForce
          node.ay += (node.targetY - node.y) * springForce
          node.vx *= dampingMorph
          node.vy *= dampingMorph
          
          // Keep a tiny bit of oscillation for a "breathing" shape
          const breathingScale = morphState === 'holding' ? 0.24 * holdMotionScale : 0.15
          node.ax += oscX * breathingScale
          node.ay += oscY * breathingScale

          if (morphState === 'holding') {
            const radialX = node.targetX - width / 2
            const radialY = node.targetY - height / 2
            const radialLength = Math.max(1, Math.hypot(radialX, radialY))
            const tangentialX = -radialY / radialLength
            const tangentialY = radialX / radialLength
            const circulation = 0.0018 * holdMotionScale * (0.6 + node.z * 0.4)
            node.ax += tangentialX * circulation
            node.ay += tangentialY * circulation
          }

          // Morph Z depth
          node.z += (node.targetZ - node.z) * 0.02
        }

        node.clickFlash = Math.max(0, node.clickFlash - 0.018)
      }

      const hubs = nodes.filter((node) => node.tier === 'hub')
      const applyHubPull = !isShapeMorphActive()
      for (const node of nodes) {
        // Soft boundary reflection
        if (node.x < BORDER_PADDING) node.ax += 0.002
        if (node.x > width - BORDER_PADDING) node.ax -= 0.002
        if (node.y < BORDER_PADDING) node.ay += 0.002
        if (node.y > height - BORDER_PADDING) node.ay -= 0.002

        if (!applyHubPull || node.tier === 'hub') continue

        let nearestHub: GraphNode | null = null
        let nearestDist = Infinity
        for (const hub of hubs) {
          const dx = hub.x - node.x
          const dy = hub.y - node.y
          const dist = Math.sqrt(dx * dx + dy * dy)
          if (dist < nearestDist) {
            nearestDist = dist
            nearestHub = hub
          }
        }

        if (!nearestHub) continue
        const desiredDist = node.tier === 'relay' ? 120 : 178
        if (nearestDist > desiredDist) {
          const dx = nearestHub.x - node.x
          const dy = nearestHub.y - node.y
          const dist = Math.max(nearestDist, 1)
          const pull = (nearestDist - desiredDist) * HUB_PULL
          node.ax += (dx / dist) * pull
          node.ay += (dy / dist) * pull
        }
      }

      if (mouseActive) {
        for (const node of nodes) {
          const dx = mouseX - node.x
          const dy = mouseY - node.y
          const dist2 = dx * dx + dy * dy
          const dist = Math.sqrt(dist2)
          if (dist < MOUSE_RADIUS && dist > 1) {
            const strength = (MOUSE_ATTRACT / dist2) * (1 - dist / MOUSE_RADIUS)
            node.ax += (dx / dist) * strength / node.mass
            node.ay += (dy / dist) * strength / node.mass
          }
        }
      }

      for (let index = clickRipples.length - 1; index >= 0; index -= 1) {
        const ripple = clickRipples[index]
        ripple.radius += ripple.velocity
        ripple.life += 0.02
        ripple.alpha = Math.max(0, 1 - ripple.life * 1.15)
        if (ripple.alpha <= 0) {
          clickRipples.splice(index, 1)
          continue
        }

        const influenceRadius = ripple.radius + 72
        for (const node of nodes) {
          const dx = node.x - ripple.x
          const dy = node.y - ripple.y
          const dist = Math.sqrt(dx * dx + dy * dy)
          if (dist <= 1 || dist > influenceRadius) continue

          const band = 1 - Math.abs(dist - ripple.radius) / 72
          if (band <= 0) continue
          const impulse = (band * ripple.intensity * 0.018) / node.mass
          node.ax += (dx / dist) * impulse
          node.ay += (dy / dist) * impulse

          if (ripple.sourceNode >= 0 && band > 0.72) {
            node.clickFlash = Math.min(1, node.clickFlash + band * 0.06)
          }
        }
      }

      for (const node of nodes) {
        node.vx = (node.vx + node.ax) * DAMPING
        node.vy = (node.vy + node.ay) * DAMPING

        const speed = Math.sqrt(node.vx * node.vx + node.vy * node.vy)
        if (speed > node.speedLimit) {
          node.vx = (node.vx / speed) * node.speedLimit
          node.vy = (node.vy / speed) * node.speedLimit
        }

        node.x += node.vx
        node.y += node.vy

        if (node.x <= 0) {
          node.x = 0
          node.vx *= -BORDER_BOUNCE
        }
        if (node.x >= width) {
          node.x = width
          node.vx *= -BORDER_BOUNCE
        }
        if (node.y <= 0) {
          node.y = 0
          node.vy *= -BORDER_BOUNCE
        }
        if (node.y >= height) {
          node.y = height
          node.vy *= -BORDER_BOUNCE
        }

        node.x = Math.max(0, Math.min(width, node.x))
        node.y = Math.max(0, Math.min(height, node.y))
      }
    }

    const pulseStep = () => {
      const connectionDist = getConnectionDist()
      const connectionDistSq = connectionDist * connectionDist
      const packetSpawnScale = getPacketSpawnScale()
      const allowPacketSpawns = morphState !== 'morphing'
      const maxPackets = Math.max(12, Math.round(18 * packetSpawnScale))
      const hubSpawnChance = morphState === 'holding'
        ? clamp(0.72 + (packetSpawnScale - 1) * 0.4, 0.62, 0.92)
        : 1
      const relayActivationThreshold = morphState === 'holding'
        ? clamp(0.46 - (packetSpawnScale - 1) * 0.18, 0.24, 0.46)
        : 0.4

      for (let index = 0; index < nodes.length; index += 1) {
        const node = nodes[index]

        node.glowIntensity += node.glowDir * node.glowVelocity
        if (node.glowIntensity >= node.glowCeil) {
          node.glowIntensity = node.glowCeil
          node.glowDir = -1
        }
        if (node.glowIntensity <= node.glowFloor) {
          node.glowIntensity = node.glowFloor
          node.glowDir = 1
        }

        node.pulseTimer -= 1
        if (node.pulseTimer <= 0) {
          node.pulseTimer = node.pulseInterval
          node.pulsePhase = 0
          node.pulseAlpha = node.pulseStrength

          // --- Workflow Metaphor: Parallel, Conditional, Await ---
          if (
            allowPacketSpawns &&
            node.tier === 'hub' &&
            packets.length < maxPackets &&
            Math.random() < hubSpawnChance
          ) {
            // HUB: "Parallel Burst" - 발사 시 주변의 여러 노드로 동시 다발적 패킷 전송
            const targets: number[] = []
            const burstDistSq = connectionDistSq * 1.44
            for (let j = 0; j < nodes.length; j += 1) {
              if (j === index) continue
              const dx = node.x - nodes[j].x
              const dy = node.y - nodes[j].y
              if (dx * dx + dy * dy < burstDistSq) targets.push(j)
            }
            const burstCount = Math.min(targets.length, Math.floor(2 + Math.random() * 3))
            for (let selected = 0; selected < burstCount; selected += 1) {
              const swapIndex = selected + Math.floor(Math.random() * (targets.length - selected))
              const nextTarget = targets[swapIndex]
              targets[swapIndex] = targets[selected]
              targets[selected] = nextTarget
              packets.push(spawnPacket(index, nextTarget, 'parallel'))
            }
          } else if (
            allowPacketSpawns &&
            node.tier === 'relay' &&
            Math.random() > relayActivationThreshold &&
            packets.length < maxPackets
          ) {
            // RELAY: "Conditional Route" or "Await Charge"
            let bestIdx = -1
            let bestDistSq = Infinity
            for (let j = 0; j < nodes.length; j += 1) {
              if (j === index) continue
              const dx = node.x - nodes[j].x
              const dy = node.y - nodes[j].y
              const distSq = dx * dx + dy * dy
              if (distSq < connectionDistSq && distSq < bestDistSq) {
                bestDistSq = distSq
                bestIdx = j
              }
            }
            if (bestIdx >= 0) {
              const isAwait = Math.random() > 0.7
              packets.push(spawnPacket(index, bestIdx, isAwait ? 'await' : 'conditional'))
            }
          }
        }

        if (node.pulseAlpha > 0) {
          node.pulsePhase += 0.0105 + node.pulseStrength * 0.002
          node.pulseAlpha = Math.max(0, node.pulseAlpha - (0.0065 + node.pulseStrength * 0.0015))
        }
      }
    }

    const packetStep = () => {
      const connectionDist = getConnectionDist()
      const connectionDistSq = connectionDist * connectionDist
      for (let index = packets.length - 1; index >= 0; index -= 1) {
        const packet = packets[index]
        packet.t += packet.speed
        if (packet.t >= 1) {
          // --- Workflow Metaphor: Await Resolve ---
          const target = nodes[packet.toIdx]
          if (target && packet.type === 'await') {
            target.awaitCharge = (target.awaitCharge || 0) + 1
            if (target.awaitCharge >= 2) {
              // Await fulfilled! Burst a strong pulse and route
              target.pulsePhase = 0
              target.pulseAlpha = 1
              target.glowIntensity = 1
              target.awaitCharge = 0
              
              // Conditional forwarding after await
              let nextTarget = -1
              for (let j = 0; j < nodes.length; j += 1) {
                if (j === packet.toIdx || j === packet.fromIdx) continue
                const dx = target.x - nodes[j].x
                const dy = target.y - nodes[j].y
                if (dx * dx + dy * dy < connectionDistSq) {
                  nextTarget = j
                  break
                }
              }
              if (nextTarget >= 0) packets.push(spawnPacket(packet.toIdx, nextTarget, 'conditional'))
            }
          } else if (target && target.tier === 'leaf') {
             // Leaf nodes glow slightly on receive
             target.glowIntensity = Math.min(1, target.glowIntensity + 0.3)
          }

          packets.splice(index, 1)
        }
      }
    }

    const draw = () => {
      ctx.clearRect(0, 0, width, height)

      const accentCore = palette.accent
      const accentStrong = palette.accentHover
      const accentGlow = palette.accentMuted
      const highlight = palette.text
      const connectionDist = getConnectionDist()
      const connectionDistSq = connectionDist * connectionDist
      const hubHaloScale = getHubHaloScale()
      const hubLinkScale = getHubLinkScale()
      const hubHaloAlphaScale = 0.72 + hubHaloScale * 0.28
      const morphBlend = getMorphBlend()

      // Determine Mouse Parallax Offsets with smooth interpolation (Lerp) to prevent sudden jumps
      const centerX = width / 2
      const centerY = height / 2
      
      const targetMouseX = mouseActive ? mouseX : centerX
      const targetMouseY = mouseActive ? mouseY : centerY

      currentEffMouseX += (targetMouseX - currentEffMouseX) * 0.06
      currentEffMouseY += (targetMouseY - currentEffMouseY) * 0.06

      const projectedNodes = nodes.map((node, index) => {
        const parallaxX = node.x + (currentEffMouseX - centerX) * (node.z - 0.5) * -0.12
        const parallaxY = node.y + (currentEffMouseY - centerY) * (node.z - 0.5) * -0.12
        const perspectiveScale = 0.84 + node.z * (0.24 + morphBlend * 0.08) + node.perspectiveBias
        return {
          index,
          node,
          x: centerX + (parallaxX - centerX) * perspectiveScale,
          y: centerY + (parallaxY - centerY) * perspectiveScale,
          ambientScale: 0.6 + node.z * 0.4,
          nodeScale: 0.7 + node.z * 0.3,
          depthAlpha: 0.85 + node.z * 0.15,
        }
      })

      // Cache projections once per frame to avoid repeating the same perspective math in edge loops.
      const sortedProjectedNodes = [...projectedNodes].sort((left, right) => left.node.z - right.node.z)

      for (const projected of sortedProjectedNodes) {
        const { node, x: px, y: py, ambientScale } = projected
        if (node.tier !== 'hub') continue
        const ambientRadius = (110 + node.glowIntensity * 38) * ambientScale * hubHaloScale * node.haloBias
        
        const glow = ctx.createRadialGradient(px, py, 0, px, py, ambientRadius)
        glow.addColorStop(0, withAlpha(accentGlow, (isLight ? 0.38 : 0.28) * hubHaloAlphaScale))
        glow.addColorStop(0.4, withAlpha(accentCore, (isLight ? 0.16 : 0.12) * hubHaloAlphaScale))
        glow.addColorStop(1, withAlpha(accentGlow, 0))
        ctx.fillStyle = glow
        ctx.beginPath()
        ctx.arc(px, py, ambientRadius, 0, Math.PI * 2)
        ctx.fill()
      }

      for (let i = 0; i < nodes.length; i += 1) {
        for (let j = i + 1; j < nodes.length; j += 1) {
          const a = nodes[i]
          const b = nodes[j]
          const projectedA = projectedNodes[i]
          const projectedB = projectedNodes[j]
          const aPx = projectedA.x
          const aPy = projectedA.y
          const bPx = projectedB.x
          const bPy = projectedB.y

          const dx = aPx - bPx
          const dy = aPy - bPy
          const distSq = dx * dx + dy * dy
          if (distSq >= connectionDistSq) continue
          const dist = Math.sqrt(distSq)

          const falloff = 1 - dist / connectionDist
          const avgZ = a.z * 0.5 + b.z * 0.5
          const depthDelta = Math.abs(a.z - b.z)
          const depthCohesion = 0.74 + (1 - depthDelta) * 0.26
          const involvesHub = a.tier === 'hub' || b.tier === 'hub'
          const edgeFocusScale = involvesHub ? (0.84 + hubLinkScale * 0.16) : 1
          const edgeWidthScale = involvesHub ? hubLinkScale : 1
          const edgeVisibilityBoost = involvesHub ? 1.16 : 1.08

          // Restore clear visibility for AI OS workflow
          const edgeAlpha = falloff * (isLight ? 0.72 : 0.6) * (0.82 + avgZ * 0.24) * edgeFocusScale * depthCohesion * edgeVisibilityBoost
          const glowAlpha = falloff * (isLight ? 0.34 : 0.28) * (0.82 + avgZ * 0.24) * edgeFocusScale * depthCohesion * edgeVisibilityBoost
          if (edgeAlpha < 0.02 && glowAlpha < 0.015) continue

          const softGradient = ctx.createLinearGradient(aPx, aPy, bPx, bPy)
          softGradient.addColorStop(0, withAlpha(accentGlow, glowAlpha))
          softGradient.addColorStop(0.5, withAlpha(accentCore, glowAlpha * 0.9))
          softGradient.addColorStop(1, withAlpha(accentGlow, glowAlpha * 0.7))
          
          ctx.beginPath()
          const baseWidth1 = involvesHub ? 2.25 * edgeWidthScale : 1.45
          ctx.lineWidth = (baseWidth1 * falloff + 0.15) * (0.7 + avgZ * 0.3)
          ctx.strokeStyle = softGradient
          ctx.moveTo(aPx, aPy)
          ctx.lineTo(bPx, bPy)
          ctx.stroke()

          const coreGradient = ctx.createLinearGradient(aPx, aPy, bPx, bPy)
          coreGradient.addColorStop(0, withAlpha(accentCore, edgeAlpha))
          coreGradient.addColorStop(0.5, withAlpha(accentStrong, edgeAlpha * 0.95))
          coreGradient.addColorStop(1, withAlpha(accentCore, edgeAlpha * 0.8))
          
          ctx.beginPath()
          const baseWidth2 = involvesHub ? 0.95 * edgeWidthScale : 0.68
          ctx.lineWidth = (baseWidth2 * falloff + 0.15) * (0.7 + avgZ * 0.3)
          ctx.strokeStyle = coreGradient
          ctx.moveTo(aPx, aPy)
          ctx.lineTo(bPx, bPy)
          ctx.stroke()
        }
      }

      // Sort packets by target/source average Z to draw back-to-front
      const sortedPackets = [...packets].sort((a, b) => {
         const za = (nodes[a.fromIdx]?.z + nodes[a.toIdx]?.z) / 2 || 0
         const zb = (nodes[b.fromIdx]?.z + nodes[b.toIdx]?.z) / 2 || 0
         return za - zb
      })

      for (const packet of sortedPackets) {
        const from = nodes[packet.fromIdx]
        const to = nodes[packet.toIdx]
        if (!from || !to) continue

        const projectedFrom = projectedNodes[packet.fromIdx]
        const projectedTo = projectedNodes[packet.toIdx]
        const fromPx = projectedFrom.x
        const fromPy = projectedFrom.y
        const toPx = projectedTo.x
        const toPy = projectedTo.y

        const px = fromPx + (toPx - fromPx) * packet.t
        const py = fromPy + (toPy - fromPy) * packet.t

        // Calculate packet depth based on progress t
        const pktZ = from.z + (to.z - from.z) * packet.t
        const pktScale = 0.7 + pktZ * 0.3
        const pktAlphaScale = 0.8 + pktZ * 0.2

        // Color coding by workflow type (Dynamic theme-based)
        let pktColorStrong = accentStrong
        let pktColorCore = accentCore
        let pktGlowBoost = 1

        if (packet.type === 'parallel') {
          // Brighter, faster
          pktGlowBoost = 1.5
        } else if (packet.type === 'await') {
          // Slower, heavier core
          pktColorStrong = accentCore
          pktColorCore = accentGlow
          pktGlowBoost = 2.0
        }

        // Clean Packet Glow
        const glow = ctx.createRadialGradient(px, py, 0, px, py, packet.size * 6 * pktScale * pktGlowBoost)
        glow.addColorStop(0, withAlpha(pktColorStrong, (isLight ? 0.7 : 0.6) * pktAlphaScale))
        glow.addColorStop(0.3, withAlpha(pktColorCore, (isLight ? 0.4 : 0.3) * pktAlphaScale))
        glow.addColorStop(1, withAlpha(accentGlow, 0))

        ctx.beginPath()
        ctx.fillStyle = glow
        ctx.arc(px, py, packet.size * 6 * pktScale * pktGlowBoost, 0, Math.PI * 2)
        ctx.fill()

        ctx.beginPath()
        ctx.fillStyle = withAlpha(packet.type === 'parallel' ? '#ffffff' : pktColorStrong, (isLight ? 1 : packet.alpha) * pktAlphaScale)
        ctx.arc(px, py, packet.size * (isLight ? 1.2 : 0.9) * pktScale, 0, Math.PI * 2)
        ctx.fill()
      }

      for (const ripple of clickRipples) {
        const alpha = ripple.alpha * (isLight ? 0.34 : 0.42)
        if (alpha <= 0) continue

        const glow = ctx.createRadialGradient(ripple.x, ripple.y, ripple.radius * 0.4, ripple.x, ripple.y, ripple.radius * 1.45)
        glow.addColorStop(0, withAlpha(accentStrong, alpha * 0.7))
        glow.addColorStop(0.4, withAlpha(accentCore, alpha * 0.28))
        glow.addColorStop(1, withAlpha(accentGlow, 0))
        ctx.beginPath()
        ctx.fillStyle = glow
        ctx.arc(ripple.x, ripple.y, ripple.radius * 1.45, 0, Math.PI * 2)
        ctx.fill()

        ctx.beginPath()
        ctx.strokeStyle = withAlpha(accentStrong, alpha)
        ctx.lineWidth = 1.3 + ripple.intensity * 0.7
        ctx.arc(ripple.x, ripple.y, ripple.radius, 0, Math.PI * 2)
        ctx.stroke()
      }

      for (const projected of sortedProjectedNodes) {
        const { node, x: px, y: py, nodeScale: scale, depthAlpha } = projected
        const glowScale = node.tier === 'hub'
          ? 5 * (0.92 + hubHaloScale * 0.08)
          : node.tier === 'relay'
            ? 3.5
            : 2.5
        const glowRadius = node.radius * glowScale * scale * node.haloBias
        const glowColor = node.tier === 'hub' ? accentStrong : accentGlow
        const glowAlpha = (isLight ? 0.35 : 0.28) * (node.glowIntensity + node.clickFlash * 0.22) * depthAlpha
        const glow = ctx.createRadialGradient(px, py, 0, px, py, glowRadius)
        glow.addColorStop(0, withAlpha(glowColor, glowAlpha))
        glow.addColorStop(1, withAlpha(glowColor, 0))
        ctx.beginPath()
        ctx.fillStyle = glow
        ctx.arc(px, py, glowRadius, 0, Math.PI * 2)
        ctx.fill()

        if (node.pulseAlpha > 0 && node.pulsePhase < 1) {
          // Ripple effect - clean AI OS data pulse
          const ringRadius = (
            node.radius + Math.pow(node.pulsePhase, 0.8) * (node.tier === 'hub' ? 64 : 36) * node.pulseStrength
          ) * scale
          const ringColor = node.tier === 'hub' ? accentStrong : accentCore
          ctx.beginPath()
          ctx.globalAlpha = node.pulseAlpha * (isLight ? 0.25 : 0.35) * depthAlpha
          ctx.strokeStyle = withAlpha(ringColor, 1)
          ctx.lineWidth = (node.tier === 'hub' ? 1.2 : 0.8) * (1 - node.pulsePhase) * scale
          ctx.arc(px, py, ringRadius, 0, Math.PI * 2)
          ctx.stroke()
          ctx.globalAlpha = 1
        }

        ctx.beginPath()
        ctx.fillStyle = withAlpha(
          accentCore,
          (node.tier === 'hub' ? 0.98 : node.tier === 'relay' ? 0.9 : 0.82) * depthAlpha * (1 + node.clickFlash * 0.12),
        )
        ctx.shadowBlur = (node.tier === 'hub' ? 18 : 10) * scale * (1 + node.clickFlash * 0.22)
        ctx.shadowColor = withAlpha(accentStrong, (isLight ? 0.42 : 0.42) * depthAlpha)
        ctx.arc(px, py, node.radius * scale, 0, Math.PI * 2)
        ctx.fill()

        ctx.beginPath()
        ctx.shadowBlur = 0
        ctx.fillStyle = withAlpha(highlight, (node.tier === 'hub' ? 0.28 : 0.18) * depthAlpha * (1 + node.clickFlash * 0.18))
        ctx.arc(
          px - node.radius * 0.26 * scale * node.specularBias,
          py - node.radius * 0.26 * scale * node.specularBias,
          node.radius * 0.34 * scale * node.specularBias,
          0,
          Math.PI * 2,
        )
        ctx.fill()
      }

      ctx.globalAlpha = 1
      ctx.shadowBlur = 0
      ctx.shadowColor = 'transparent'
    }

    const animate = (timestamp = 0) => {
      if (disposed || !shouldAnimate()) {
        running = false
        raf = 0
        return
      }

      if (timestamp > 0 && lastFrameTime > 0 && timestamp - lastFrameTime < TARGET_FRAME_INTERVAL_MS) {
        raf = window.requestAnimationFrame(animate)
        return
      }
      lastFrameTime = timestamp

      physicsStep()
      pulseStep()
      packetStep()
      draw()
      raf = window.requestAnimationFrame(animate)
    }

    const stopAnimation = () => {
      if (!running) return
      window.cancelAnimationFrame(raf)
      raf = 0
      running = false
    }

    const ensureAnimation = () => {
      if (!shouldAnimate()) {
        stopAnimation()
        return
      }
      if (running) return
      running = true
      raf = window.requestAnimationFrame(animate)
    }

    const handleVisibilityChange = () => {
      documentVisible = !document.hidden
      ensureAnimation()
    }

    const intersectionObserver = new IntersectionObserver(
      ([entry]) => {
        viewportVisible = entry?.isIntersecting ?? true
        ensureAnimation()
      },
      { threshold: 0.01 },
    )

    const resizeObserver = new ResizeObserver(resize)
    const mutationObserver = new MutationObserver(refreshPalette)

    refreshPalette()
    resize()
    for (let index = 0; index < 2; index += 1) {
      physicsStep()
      pulseStep()
      packetStep()
    }
    draw()

    resizeObserver.observe(host)
    resizeObserver.observe(scrollRoot)
    if (content instanceof HTMLElement) {
      resizeObserver.observe(content)
    }
    intersectionObserver.observe(host)
    mutationObserver.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['data-theme', 'data-accent', 'class', 'style'],
    })
    document.addEventListener('visibilitychange', handleVisibilityChange)
    ensureAnimation()

    return () => {
      disposed = true
      stopAnimation()
      resizeObserver.disconnect()
      intersectionObserver.disconnect()
      mutationObserver.disconnect()
      document.removeEventListener('visibilitychange', handleVisibilityChange)
      host.removeEventListener('mousemove', onMouseMove)
      host.removeEventListener('mouseleave', onMouseLeave)
      canvas.removeEventListener('click', onCanvasClick)
      accentProbe.remove()
      accentHoverProbe.remove()
      accentMutedProbe.remove()
      textProbe.remove()
    }
  }), [isActive])

  return <canvas ref={canvasRef} className={className} aria-hidden="true" />
})

export default WelcomeGraphCanvas
