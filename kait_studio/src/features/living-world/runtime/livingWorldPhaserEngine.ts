import Phaser from 'phaser'
import type {
  PixelAIInstance,
  SimulatorFurniture,
  SimulatorMapManifest,
  SimulatorWall,
  SimulatorZone,
} from '../livingWorldApi'

export type EntryMode = 'ai_token' | 'account'
export type ActorKind = 'ai' | 'player'
export type ActorDirection = 'north' | 'south' | 'east' | 'west'
export type ActorMood = 'idle' | 'walking' | 'working' | 'resting' | 'meeting' | 'drinking' | 'chatting'
export type TaskKind = 'work' | 'rest' | 'meeting' | 'drink' | 'library' | 'snack' | 'planning'

export interface ActorNeeds {
  fatigue: number
  thirst: number
  focus: number
}

interface ActorProfile {
  bodyLayer: string
  headLayer: string
  hairLayer: string
  topLayer: string
  legsLayer: string
  bootsLayer: string
}

interface ActorTarget {
  x: number
  y: number
}

interface RuntimeActor {
  id: string
  kind: ActorKind
  name: string
  aiInstanceId: string | null
  category: string
  x: number
  y: number
  dir: ActorDirection
  mood: ActorMood
  needs: ActorNeeds
  profile: ActorProfile
  targetPoint: ActorTarget | null
  targetFurnitureId: string | null
  task: TaskKind | null
  taskUntil: number
  nextDecisionAt: number
  bubble: string
  bubbleUntil: number
  lockUntil: number
  isHovered: boolean
  isSelected: boolean
  animTime: number
  view: {
    container: Phaser.GameObjects.Container
    layers: Phaser.GameObjects.Sprite[]
    miniTag: Phaser.GameObjects.Text
    nameTag: Phaser.GameObjects.Text
    bubbleBg: Phaser.GameObjects.Rectangle
    bubbleText: Phaser.GameObjects.Text
    detailTag: Phaser.GameObjects.Text
    selectRing: Phaser.GameObjects.Ellipse
  }
}

interface RuntimeFurniture {
  data: SimulatorFurniture
  anchor: ActorTarget
  render: Phaser.GameObjects.Container
}

export interface RuntimeActorSnapshot {
  id: string
  kind: ActorKind
  name: string
  aiInstanceId: string | null
  category: string
  mood: ActorMood
  needs: ActorNeeds
  bubble: string
}

interface LivingWorldEngineOptions {
  mount: HTMLElement
  manifest: SimulatorMapManifest
  onActorSelected?: (actor: RuntimeActorSnapshot | null) => void
  onWorldEvent?: (text: string) => void
}

const FRAME_SIZE = 64
const FRAME_COLUMNS = 13
const WALK_FRAME_COUNT = 8
const WALK_FRAME_MS = 118
const ANIMATION_START_OFFSET = 1
const SPRITE_SCALE = 0.7
const PLAYER_SPEED_TILES_PER_SEC = 2.1
const NPC_SPEED_TILES_PER_SEC = 1.45
const CATEGORY_BASE_COLORS = [0x6ea8e7, 0x84b38f, 0xc28eb2, 0xd9a47c, 0x82bfc1, 0xa8a0d1]

const LAYER_ASSETS: Record<string, string> = {
  body_light: '/assets/pixel/lpc/body_light.png',
  body_brown: '/assets/pixel/lpc/body_brown.png',
  body_olive: '/assets/pixel/lpc/body_olive.png',
  head_light: '/assets/pixel/lpc/head_light.png',
  head_brown: '/assets/pixel/lpc/head_brown.png',
  head_olive: '/assets/pixel/lpc/head_olive.png',
  hair_plain: '/assets/pixel/lpc/hair_plain.png',
  hair_braid: '/assets/pixel/lpc/hair_braid.png',
  hair_ponytail2: '/assets/pixel/lpc/hair_ponytail2.png',
  top_navy: '/assets/pixel/lpc/top_navy.png',
  top_maroon: '/assets/pixel/lpc/top_maroon.png',
  top_forest: '/assets/pixel/lpc/top_forest.png',
  legs_navy: '/assets/pixel/lpc/legs_navy.png',
  legs_maroon: '/assets/pixel/lpc/legs_maroon.png',
  legs_forest: '/assets/pixel/lpc/legs_forest.png',
  boots_brown: '/assets/pixel/lpc/boots_brown.png',
  boots_black: '/assets/pixel/lpc/boots_black.png',
  boots_gray: '/assets/pixel/lpc/boots_gray.png',
}

const WALK_ROW_BY_DIRECTION: Record<ActorDirection, number> = {
  north: 9,
  west: 10,
  south: 11,
  east: 12,
}

function createId(prefix: string): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `${prefix}_${crypto.randomUUID()}`
  }
  return `${prefix}_${Date.now()}_${Math.random().toString(16).slice(2)}`
}

function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value))
}

function saturateNeed(value: number): number {
  return clamp(value, 0, 100)
}

function hashString(value: string): number {
  let hash = 0
  for (let i = 0; i < value.length; i += 1) {
    hash = (hash * 31 + value.charCodeAt(i)) | 0
  }
  return Math.abs(hash)
}

function pickBySeed<T>(seed: number, values: T[]): T {
  return values[seed % values.length] || values[0]
}

function normalizeCategory(category: string | null | undefined): string {
  const text = String(category || '').trim()
  return text || '_uncategorized'
}

function resolveDirection(dx: number, dy: number, fallback: ActorDirection): ActorDirection {
  if (Math.abs(dx) < 0.001 && Math.abs(dy) < 0.001) return fallback
  if (Math.abs(dx) > Math.abs(dy)) return dx > 0 ? 'east' : 'west'
  return dy > 0 ? 'south' : 'north'
}

function pointInRect(x: number, y: number, rect: { x: number; y: number; w: number; h: number }): boolean {
  return x >= rect.x && x < rect.x + rect.w && y >= rect.y && y < rect.y + rect.h
}

function distance(a: { x: number; y: number }, b: { x: number; y: number }): number {
  return Math.hypot(a.x - b.x, a.y - b.y)
}

function miniName(name: string): string {
  const compact = String(name || '').trim()
  return compact ? compact.slice(0, 1).toUpperCase() : '?'
}

function floorColor(floor: string): number {
  const value = String(floor || '').toLowerCase()
  if (value === 'wood') return 0x9b846f
  if (value === 'navy') return 0x556679
  if (value === 'hall') return 0xb4bdc9
  return 0xacb7c4
}

function wallColor(): number {
  return 0x586678
}

function shadeColor(hex: number, amount: number): number {
  const clamped = clamp(amount, -1, 1)
  const adjust = (channel: number): number => clamp(Math.round(channel + 255 * clamped), 0, 255)
  const r = adjust((hex >> 16) & 0xff)
  const g = adjust((hex >> 8) & 0xff)
  const b = adjust(hex & 0xff)
  return (r << 16) | (g << 8) | b
}

function furnitureColor(kind: string): number {
  const value = String(kind || '').toLowerCase()
  if (value === 'desk' || value === 'table') return 0x8d725d
  if (value === 'sofa') return 0x5f7184
  if (value === 'bookshelf' || value === 'whiteboard') return 0x8694a3
  if (value === 'vending' || value === 'watercooler') return 0x7f93ab
  return 0x8595a8
}

function randomPointInZone(zone: SimulatorZone): ActorTarget {
  return {
    x: clamp(zone.x + 1 + Math.random() * (zone.w - 2), zone.x + 0.5, zone.x + zone.w - 0.6),
    y: clamp(zone.y + 1 + Math.random() * (zone.h - 2), zone.y + 0.5, zone.y + zone.h - 0.6),
  }
}

function furnitureAnchor(furniture: SimulatorFurniture): ActorTarget {
  const centerX = furniture.x + furniture.w / 2
  const centerY = furniture.y + furniture.h / 2
  const facing = String(furniture.facing || '').toLowerCase()

  if (facing === 'north') return { x: centerX, y: furniture.y + furniture.h + 0.25 }
  if (facing === 'south') return { x: centerX, y: furniture.y - 0.25 }
  if (facing === 'west') return { x: furniture.x + furniture.w + 0.25, y: centerY }
  if (facing === 'east') return { x: furniture.x - 0.25, y: centerY }
  return { x: centerX, y: centerY }
}

function toTaskKind(interaction: string): TaskKind {
  const value = String(interaction || '').toLowerCase()
  if (value === 'rest') return 'rest'
  if (value === 'meeting') return 'meeting'
  if (value === 'drink') return 'drink'
  if (value === 'library') return 'library'
  if (value === 'snack') return 'snack'
  if (value === 'planning') return 'planning'
  return 'work'
}

function resolveObjectiveTask(needs: ActorNeeds): TaskKind {
  if (needs.fatigue >= 72) return 'rest'
  if (needs.thirst >= 66) return 'drink'
  if (needs.focus <= 35) return 'meeting'
  return 'work'
}

function scoreFurniture(
  actor: RuntimeActor,
  furniture: RuntimeFurniture,
  task: TaskKind,
  occupancy: Map<string, string>
): number {
  const distanceScore = distance({ x: actor.x, y: actor.y }, furniture.anchor)
  const occupiedBy = occupancy.get(furniture.data.id)
  const occupiedPenalty = furniture.data.is_occupiable && occupiedBy && occupiedBy !== actor.id ? 1000 : 0
  const menuBoost = furniture.data.has_menu ? -0.2 : 0
  const kindBoost = furniture.data.kind === 'sofa' && task === 'rest' ? -0.5 : 0
  return distanceScore + occupiedPenalty + menuBoost + kindBoost
}

function updateNeedsDuringTask(needs: ActorNeeds, task: TaskKind | null, deltaScale: number): ActorNeeds {
  const next = { ...needs }
  next.fatigue = saturateNeed(next.fatigue + 0.08 * deltaScale)
  next.thirst = saturateNeed(next.thirst + 0.1 * deltaScale)
  next.focus = saturateNeed(next.focus - 0.06 * deltaScale)

  if (!task) return next

  if (task === 'rest') {
    next.fatigue = saturateNeed(next.fatigue - 0.55 * deltaScale)
    next.focus = saturateNeed(next.focus + 0.12 * deltaScale)
  }
  if (task === 'drink' || task === 'snack') {
    next.thirst = saturateNeed(next.thirst - 0.9 * deltaScale)
    next.focus = saturateNeed(next.focus + 0.04 * deltaScale)
  }
  if (task === 'work' || task === 'library' || task === 'planning') {
    next.focus = saturateNeed(next.focus + 0.25 * deltaScale)
  }
  if (task === 'meeting') {
    next.focus = saturateNeed(next.focus + 0.18 * deltaScale)
    next.fatigue = saturateNeed(next.fatigue + 0.03 * deltaScale)
  }

  return next
}

function taskToMood(task: TaskKind | null): ActorMood {
  if (task === 'rest') return 'resting'
  if (task === 'meeting') return 'meeting'
  if (task === 'drink' || task === 'snack') return 'drinking'
  if (task === 'work' || task === 'library' || task === 'planning') return 'working'
  return 'idle'
}

function buildTaskBubble(name: string, task: TaskKind): string {
  if (task === 'rest') return `${name}: short break.`
  if (task === 'drink') return `${name}: hydration.`
  if (task === 'snack') return `${name}: checking vending.`
  if (task === 'meeting') return `${name}: meeting prep.`
  if (task === 'planning') return `${name}: planning board.`
  if (task === 'library') return `${name}: searching docs.`
  return `${name}: deep work.`
}

function buildTaskLog(name: string, furniture: SimulatorFurniture, task: TaskKind): string {
  const action =
    task === 'rest'
      ? 'starts resting'
      : task === 'drink'
        ? 'moves to water'
        : task === 'snack'
          ? 'uses vending'
          : task === 'meeting'
            ? 'joins meeting'
            : task === 'planning'
              ? 'writes plan'
              : task === 'library'
                ? 'reviews docs'
                : 'focuses on work'
  return `${name} · ${furniture.label} · ${action}`
}

class LivingWorldScene extends Phaser.Scene {
  private readonly engine: LivingWorldPhaserEngine

  constructor(engine: LivingWorldPhaserEngine) {
    super('living-world')
    this.engine = engine
  }

  preload(): void {
    this.engine.preload(this)
  }

  create(): void {
    this.engine.create(this)
  }

  update(_time: number, delta: number): void {
    this.engine.update(delta)
  }
}

export class LivingWorldPhaserEngine {
  private readonly mount: HTMLElement
  private readonly manifest: SimulatorMapManifest
  private readonly onActorSelected?: (actor: RuntimeActorSnapshot | null) => void
  private readonly onWorldEvent?: (text: string) => void
  private readonly tileSize: number
  private readonly worldWidth: number
  private readonly worldHeight: number

  private game: Phaser.Game | null = null
  private scene: LivingWorldScene | null = null
  private isReady = false
  private pendingRoster: { instances: PixelAIInstance[]; mode: EntryMode } | null = null
  private actors: RuntimeActor[] = []
  private furniture: RuntimeFurniture[] = []
  private occupancy = new Map<string, string>()
  private playerIntent: { x: number; y: number } = { x: 0, y: 0 }
  private selectedActorId: string | null = null

  constructor(options: LivingWorldEngineOptions) {
    this.mount = options.mount
    this.manifest = options.manifest
    this.onActorSelected = options.onActorSelected
    this.onWorldEvent = options.onWorldEvent
    this.tileSize = this.manifest.tile_size
    this.worldWidth = this.manifest.dimensions.width * this.tileSize
    this.worldHeight = this.manifest.dimensions.height * this.tileSize

    this.bootstrap()
  }

  private bootstrap(): void {
    const scene = new LivingWorldScene(this)
    this.scene = scene

    this.game = new Phaser.Game({
      type: Phaser.AUTO,
      parent: this.mount,
      width: this.worldWidth,
      height: this.worldHeight,
      backgroundColor: '#aab6c4',
      pixelArt: true,
      antialias: false,
      scene,
      scale: {
        mode: Phaser.Scale.RESIZE,
        autoCenter: Phaser.Scale.CENTER_BOTH,
      },
      fps: {
        target: 60,
        forceSetTimeOut: false,
      },
      render: {
        roundPixels: true,
      },
    })
  }

  preload(scene: Phaser.Scene): void {
    for (const [key, path] of Object.entries(LAYER_ASSETS)) {
      if (!scene.textures.exists(key)) {
        scene.load.spritesheet(key, path, {
          frameWidth: FRAME_SIZE,
          frameHeight: FRAME_SIZE,
        })
      }
    }
  }

  create(scene: LivingWorldScene): void {
    this.isReady = true
    this.drawMap(scene)
    if (this.pendingRoster) {
      const next = this.pendingRoster
      this.pendingRoster = null
      this.setRoster(next.instances, next.mode)
    }
  }

  private drawMap(scene: Phaser.Scene): void {
    const gfx = scene.add.graphics()
    gfx.fillStyle(0xa1afbf, 1)
    gfx.fillRect(0, 0, this.worldWidth, this.worldHeight)

    for (let y = 0; y < this.worldHeight; y += this.tileSize) {
      for (let x = 0; x < this.worldWidth; x += this.tileSize) {
        const isEven = ((x / this.tileSize) + (y / this.tileSize)) % 2 === 0
        const tileColor = isEven ? 0x9aa7b8 : 0x95a4b5
        gfx.fillStyle(tileColor, 0.22)
        gfx.fillRect(x, y, this.tileSize, this.tileSize)
      }
    }

    for (const zone of this.manifest.zones) {
      const base = floorColor(zone.floor)
      const zoneX = zone.x * this.tileSize
      const zoneY = zone.y * this.tileSize
      const zoneW = zone.w * this.tileSize
      const zoneH = zone.h * this.tileSize

      for (let y = zoneY; y < zoneY + zoneH; y += this.tileSize) {
        for (let x = zoneX; x < zoneX + zoneW; x += this.tileSize) {
          const even = ((x / this.tileSize) + (y / this.tileSize)) % 2 === 0
          gfx.fillStyle(shadeColor(base, even ? 0.04 : -0.03), 1)
          gfx.fillRect(x, y, this.tileSize, this.tileSize)
        }
      }

      gfx.lineStyle(1, shadeColor(base, -0.22), 0.8)
      gfx.strokeRect(zoneX + 0.5, zoneY + 0.5, zoneW - 1, zoneH - 1)

      const label = scene.add.text(zoneX + 6, zoneY + 6, zone.label, {
        fontFamily: 'monospace',
        fontSize: '10px',
        color: '#2f4560',
        backgroundColor: '#e7eef8',
        padding: { left: 4, right: 4, top: 1, bottom: 1 },
      })
      label.setDepth(34)
      label.setAlpha(0.86)
    }

    const wallBase = wallColor()
    for (const wall of this.manifest.walls) {
      const x = wall.x * this.tileSize
      const y = wall.y * this.tileSize
      const w = wall.w * this.tileSize
      const h = wall.h * this.tileSize
      const cap = Math.max(2, Math.round(this.tileSize * 0.14))

      gfx.fillStyle(shadeColor(wallBase, -0.3), 0.5)
      gfx.fillRect(x + 2, y + h, w, 2)

      gfx.fillStyle(wallBase, 1)
      gfx.fillRect(x, y, w, h)

      gfx.fillStyle(shadeColor(wallBase, 0.16), 0.95)
      gfx.fillRect(x, Math.max(0, y - cap), w, cap)

      gfx.fillStyle(shadeColor(wallBase, -0.18), 0.82)
      gfx.fillRect(x + w - 2, y, 2, h)
    }

    gfx.generateTexture('__living-world-map__', this.worldWidth, this.worldHeight)
    gfx.destroy()

    const mapSprite = scene.add.image(0, 0, '__living-world-map__')
    mapSprite.setOrigin(0, 0)
    mapSprite.setDepth(1)

    scene.add
      .ellipse(this.worldWidth * 0.36, this.worldHeight * 0.22, this.worldWidth * 1.15, this.worldHeight * 0.88, 0xf6fbff, 0.12)
      .setDepth(2)

    scene.add
      .rectangle(this.worldWidth * 0.5, this.worldHeight * 0.5, this.worldWidth, this.worldHeight, 0x131b26, 0.08)
      .setDepth(3)

    this.furniture = this.manifest.furniture.map((item) => {
      const render = this.createFurnitureRender(scene, item)
      render.setDepth(120 + Math.floor((item.y + item.h) * 8) + (item.depth || 0))
      const anchor = furnitureAnchor(item)
      return { data: item, anchor, render }
    })
  }

  private createFurnitureRender(scene: Phaser.Scene, item: SimulatorFurniture): Phaser.GameObjects.Container {
    const width = item.w * this.tileSize
    const height = item.h * this.tileSize
    const depth = Math.max(3, Math.round(this.tileSize * 0.18))
    const baseColor = furnitureColor(item.kind)
    const centerX = (item.x + item.w / 2) * this.tileSize
    const centerY = (item.y + item.h / 2) * this.tileSize

    const shadow = scene.add.ellipse(0, height * 0.5 + depth + 2, width * 0.92, Math.max(6, depth * 2), 0x111a25, 0.28)
    const top = scene.add.rectangle(0, -depth * 0.28, width, height, shadeColor(baseColor, 0.05), 0.98)
    top.setStrokeStyle(1, shadeColor(baseColor, 0.22), 0.9)

    const front = scene.add.rectangle(0, height * 0.5 - depth * 0.3, width, depth, shadeColor(baseColor, -0.24), 0.96)
    const seam = scene.add.line(
      0,
      height * 0.5 - depth * 0.82,
      -width * 0.5,
      0,
      width * 0.5,
      0,
      shadeColor(baseColor, -0.34),
      0.8
    )
    seam.setLineWidth(1, 1)

    const badgeColor = item.has_menu ? 0xd5f0ff : item.is_occupiable ? 0xf8e9bf : 0xd9e1ea
    const badge = scene.add.rectangle(width * -0.5 + 4, -height * 0.5 + 4, 5, 5, badgeColor, 0.9).setOrigin(0.5)
    badge.setStrokeStyle(1, shadeColor(baseColor, -0.36), 0.9)

    const container = scene.add.container(centerX, centerY)
    container.add([shadow, top, front, seam, badge])
    return container
  }

  destroy(): void {
    this.game?.destroy(true)
    this.game = null
    this.scene = null
    this.isReady = false
    this.actors = []
    this.furniture = []
    this.occupancy.clear()
  }

  setPlayerIntent(next: { x: number; y: number }): void {
    this.playerIntent = {
      x: clamp(next.x, -1, 1),
      y: clamp(next.y, -1, 1),
    }
  }

  setRoster(instances: PixelAIInstance[], mode: EntryMode): void {
    if (!this.isReady || !this.scene) {
      this.pendingRoster = { instances, mode }
      return
    }

    this.clearActors()

    const now = Date.now()
    const aiSpawns = this.manifest.spawn_points.ai

    instances.forEach((ai, index) => {
      const spawn = aiSpawns[index % Math.max(aiSpawns.length, 1)] || { x: 4 + index, y: 4 + index }
      const category = normalizeCategory(ai.category)
      const profile = this.buildProfile(ai.ai_instance_id, category)
      const actor = this.createActor({
        id: createId('ai'),
        kind: 'ai',
        name: ai.name || `AI ${index + 1}`,
        aiInstanceId: ai.ai_instance_id,
        category,
        x: spawn.x,
        y: spawn.y,
        dir: 'south',
        mood: 'idle',
        needs: {
          fatigue: 18 + (index % 5) * 7,
          thirst: 20 + (index % 4) * 8,
          focus: 76 - (index % 4) * 6,
        },
        profile,
        targetPoint: null,
        targetFurnitureId: null,
        task: null,
        taskUntil: 0,
        nextDecisionAt: now + Math.random() * 1200,
        bubble: 'ready',
        bubbleUntil: now + 1400,
        lockUntil: 0,
        isHovered: false,
        isSelected: false,
        animTime: 0,
      })
      this.actors.push(actor)
    })

    if (mode === 'account') {
      const spawn = this.manifest.spawn_points.player[0] || { x: 3, y: this.manifest.dimensions.height - 3 }
      const player = this.createActor({
        id: createId('player'),
        kind: 'player',
        name: 'Player',
        aiInstanceId: null,
        category: 'player',
        x: spawn.x,
        y: spawn.y,
        dir: 'south',
        mood: 'idle',
        needs: { fatigue: 0, thirst: 0, focus: 0 },
        profile: {
          bodyLayer: 'body_light',
          headLayer: 'head_light',
          hairLayer: 'hair_plain',
          topLayer: 'top_navy',
          legsLayer: 'legs_navy',
          bootsLayer: 'boots_brown',
        },
        targetPoint: null,
        targetFurnitureId: null,
        task: null,
        taskUntil: 0,
        nextDecisionAt: now,
        bubble: 'WASD/Arrow',
        bubbleUntil: now + 2200,
        lockUntil: 0,
        isHovered: false,
        isSelected: false,
        animTime: 0,
      })
      this.actors.push(player)
    }

    this.selectActor(this.actors.find((item) => item.kind === 'ai')?.id || this.actors[0]?.id || null)
  }

  private clearActors(): void {
    for (const actor of this.actors) {
      actor.view.container.destroy(true)
    }
    this.actors = []
    this.occupancy.clear()
    this.selectedActorId = null
  }

  private buildProfile(seedSource: string, category: string): ActorProfile {
    const seed = hashString(`${seedSource}:${category}`)
    const bodyLayer = pickBySeed(seed + 1, ['body_light', 'body_brown', 'body_olive'])
    const headLayer = bodyLayer === 'body_brown' ? 'head_brown' : bodyLayer === 'body_olive' ? 'head_olive' : 'head_light'
    return {
      bodyLayer,
      headLayer,
      hairLayer: pickBySeed(seed + 3, ['hair_plain', 'hair_braid', 'hair_ponytail2']),
      topLayer: pickBySeed(seed + 5, ['top_navy', 'top_maroon', 'top_forest']),
      legsLayer: pickBySeed(seed + 7, ['legs_navy', 'legs_maroon', 'legs_forest']),
      bootsLayer: pickBySeed(seed + 9, ['boots_brown', 'boots_black', 'boots_gray']),
    }
  }

  private createActor(base: Omit<RuntimeActor, 'view'>): RuntimeActor {
    if (!this.scene) {
      throw new Error('Scene is not ready')
    }

    const container = this.scene.add.container(base.x * this.tileSize, base.y * this.tileSize)
    const shadow = this.scene.add.ellipse(0, 7, 24, 10, 0x1a2635, 0.38)

    const layerKeys = [
      base.profile.bodyLayer,
      base.profile.headLayer,
      base.profile.legsLayer,
      base.profile.bootsLayer,
      base.profile.topLayer,
      base.profile.hairLayer,
    ]

    const layers = layerKeys.map((key, index) => {
      const sprite = this.scene!.add.sprite(0, 4, key, 0)
      sprite.setScale(SPRITE_SCALE)
      sprite.setOrigin(0.5, 1)
      sprite.setDepth(index + 1)
      return sprite
    })

    const selectRing = this.scene.add.ellipse(0, 8, 24, 12, 0xd6e8ff, 0.18)
    selectRing.setVisible(false)

    const miniTag = this.scene.add.text(0, -40, miniName(base.name), {
      fontFamily: 'monospace',
      fontSize: '9px',
      color: '#2f4560',
      backgroundColor: '#e7eef8',
      padding: { left: 2, right: 2, top: 1, bottom: 1 },
    }).setOrigin(0.5)

    const nameTag = this.scene.add.text(0, -40, base.name, {
      fontFamily: 'monospace',
      fontSize: '9px',
      color: '#253a52',
      backgroundColor: '#e7eef8',
      padding: { left: 3, right: 3, top: 1, bottom: 1 },
    }).setOrigin(0.5)
    nameTag.setVisible(false)

    const bubbleBg = this.scene.add.rectangle(0, -56, 2, 14, 0xf2f7fc, 0.96)
    bubbleBg.setStrokeStyle(1, 0x556a83, 0.88)
    bubbleBg.setVisible(false)

    const bubbleText = this.scene.add.text(0, -56, '', {
      fontFamily: 'monospace',
      fontSize: '10px',
      color: '#273e56',
      padding: { left: 4, right: 4, top: 2, bottom: 2 },
    }).setOrigin(0.5)
    bubbleText.setVisible(false)

    const detailTag = this.scene.add.text(0, 18, '', {
      fontFamily: 'monospace',
      fontSize: '9px',
      color: '#37516d',
      backgroundColor: '#dbe7f4',
      padding: { left: 3, right: 3, top: 1, bottom: 1 },
    }).setOrigin(0.5)
    detailTag.setVisible(false)

    const hitTarget = this.scene.add.zone(0, -12, 34, 52).setOrigin(0.5)
    hitTarget.setInteractive({ useHandCursor: true })

    container.add([
      shadow,
      ...layers,
      selectRing,
      miniTag,
      nameTag,
      bubbleBg,
      bubbleText,
      detailTag,
      hitTarget,
    ])

    const actor: RuntimeActor = {
      ...base,
      view: {
        container,
        layers,
        miniTag,
        nameTag,
        bubbleBg,
        bubbleText,
        detailTag,
        selectRing,
      },
    }

    hitTarget.on('pointerdown', () => {
      this.selectActor(actor.id)
    })

    hitTarget.on('pointerover', () => {
      actor.isHovered = true
      this.refreshActorTags(actor)
    })

    hitTarget.on('pointerout', () => {
      actor.isHovered = false
      this.refreshActorTags(actor)
    })

    this.refreshActorVisual(actor, 0)
    return actor
  }

  private refreshActorTags(actor: RuntimeActor): void {
    const showDetail = actor.isSelected || actor.isHovered
    actor.view.selectRing.setVisible(actor.isSelected)
    actor.view.nameTag.setVisible(showDetail)
    actor.view.detailTag.setVisible(showDetail && actor.kind === 'ai')
    actor.view.miniTag.setVisible(!showDetail)
  }

  private frameIndexFor(actor: RuntimeActor, deltaMs: number): number {
    const row = WALK_ROW_BY_DIRECTION[actor.dir]
    const base = (row - 1) * FRAME_COLUMNS

    if (actor.mood !== 'walking' && actor.mood !== 'chatting') {
      actor.animTime = 0
      return base + ANIMATION_START_OFFSET
    }

    actor.animTime += deltaMs
    const frameOffset = (Math.floor(actor.animTime / WALK_FRAME_MS) % WALK_FRAME_COUNT) + ANIMATION_START_OFFSET
    return base + frameOffset
  }

  private refreshActorVisual(actor: RuntimeActor, deltaMs: number): void {
    const frameIndex = this.frameIndexFor(actor, deltaMs)
    actor.view.container.setPosition(actor.x * this.tileSize, actor.y * this.tileSize)
    actor.view.container.setDepth(220 + Math.floor(actor.y * 10))

    actor.view.layers.forEach((layer) => layer.setFrame(frameIndex))

    const now = Date.now()
    const showBubble = Boolean(actor.bubble) && (actor.bubbleUntil > now || actor.isSelected)
    actor.view.bubbleText.setVisible(showBubble)
    actor.view.bubbleBg.setVisible(showBubble)

    if (showBubble) {
      actor.view.bubbleText.setText(actor.bubble)
      actor.view.bubbleBg.width = actor.view.bubbleText.width + 8
      actor.view.bubbleBg.height = actor.view.bubbleText.height + 4
    }

    if (actor.kind === 'ai' && (actor.isHovered || actor.isSelected)) {
      actor.view.detailTag.setText(
        `F ${Math.round(actor.needs.fatigue)} · T ${Math.round(actor.needs.thirst)} · C ${Math.round(actor.needs.focus)}`
      )
    }

    this.refreshActorTags(actor)
  }

  private selectActor(actorId: string | null): void {
    this.selectedActorId = actorId
    for (const actor of this.actors) {
      actor.isSelected = actor.id === actorId
      this.refreshActorTags(actor)
    }

    const snapshot = this.getActorById(actorId)
    this.onActorSelected?.(snapshot)
  }

  getActorById(actorId: string | null): RuntimeActorSnapshot | null {
    if (!actorId) return null
    const actor = this.actors.find((item) => item.id === actorId)
    if (!actor) return null

    return {
      id: actor.id,
      kind: actor.kind,
      name: actor.name,
      aiInstanceId: actor.aiInstanceId,
      category: actor.category,
      mood: actor.mood,
      needs: { ...actor.needs },
      bubble: actor.bubble,
    }
  }

  getActorByAiId(aiId: string): RuntimeActorSnapshot | null {
    const actor = this.actors.find((item) => item.aiInstanceId === aiId)
    if (!actor) return null
    return this.getActorById(actor.id)
  }

  getActorSnapshots(): RuntimeActorSnapshot[] {
    return this.actors.map((actor) => ({
      id: actor.id,
      kind: actor.kind,
      name: actor.name,
      aiInstanceId: actor.aiInstanceId,
      category: actor.category,
      mood: actor.mood,
      needs: { ...actor.needs },
      bubble: actor.bubble,
    }))
  }

  setChatting(aiId: string, isChatting: boolean): void {
    const actor = this.actors.find((item) => item.aiInstanceId === aiId)
    if (!actor) return

    const now = Date.now()
    if (isChatting) {
      actor.mood = 'chatting'
      actor.bubble = `${actor.name}: ...`
      actor.bubbleUntil = now + 1800
      actor.lockUntil = now + 850
    } else {
      actor.mood = 'idle'
      actor.bubble = `${actor.name}: response done`
      actor.bubbleUntil = now + 1500
      actor.lockUntil = now + 300
    }

    this.refreshActorVisual(actor, 0)
  }

  speakChunk(aiId: string, chunk: string): void {
    const actor = this.actors.find((item) => item.aiInstanceId === aiId)
    if (!actor) return

    const now = Date.now()
    actor.mood = 'chatting'
    actor.bubble = `${actor.name}: ${chunk.slice(-20)}`
    actor.bubbleUntil = now + 2200
    actor.lockUntil = now + 700
    this.refreshActorVisual(actor, 0)
  }

  update(deltaMs: number): void {
    if (!this.actors.length) return

    const now = Date.now()
    const deltaSeconds = clamp(deltaMs / 1000, 1 / 180, 0.08)
    const deltaScale = deltaSeconds * 60
    const worldLogs: string[] = []

    for (const actor of this.actors) {
      if (actor.kind === 'player') {
        this.updatePlayer(actor, deltaSeconds, now)
        this.refreshActorVisual(actor, deltaMs)
        continue
      }

      actor.needs = updateNeedsDuringTask(actor.needs, actor.task, deltaScale)

      if (actor.lockUntil > now) {
        this.refreshActorVisual(actor, deltaMs)
        continue
      }

      if (actor.task && actor.taskUntil > now) {
        actor.mood = taskToMood(actor.task)
        if (actor.targetFurnitureId) {
          const target = this.furniture.find((item) => item.data.id === actor.targetFurnitureId)
          if (target) {
            actor.x = target.anchor.x
            actor.y = target.anchor.y
          }
        }
        if (actor.bubbleUntil < now) {
          actor.bubble = buildTaskBubble(actor.name, actor.task)
          actor.bubbleUntil = now + 1800
        }
        this.refreshActorVisual(actor, deltaMs)
        continue
      }

      if (actor.task && actor.taskUntil <= now) {
        if (actor.targetFurnitureId && this.occupancy.get(actor.targetFurnitureId) === actor.id) {
          this.occupancy.delete(actor.targetFurnitureId)
        }
        actor.task = null
        actor.taskUntil = 0
        actor.targetFurnitureId = null
        actor.targetPoint = null
        actor.nextDecisionAt = now + 350 + Math.random() * 680
        actor.mood = 'idle'
        actor.bubble = `${actor.name}: next objective`
        actor.bubbleUntil = now + 1600
      }

      if (!actor.targetPoint || now >= actor.nextDecisionAt) {
        const objective = resolveObjectiveTask(actor.needs)
        const target = this.pickFurnitureForTask(actor, objective)

        if (target) {
          actor.targetFurnitureId = target.data.id
          actor.targetPoint = target.anchor
          actor.nextDecisionAt = now + 2300 + Math.random() * 2300
          actor.bubble = `${target.data.label}`
          actor.bubbleUntil = now + 1200
        } else {
          const fallbackZone = this.manifest.zones[0]
          actor.targetPoint = fallbackZone ? randomPointInZone(fallbackZone) : { x: actor.x, y: actor.y }
          actor.targetFurnitureId = null
          actor.nextDecisionAt = now + 1700 + Math.random() * 1700
          actor.bubble = `${actor.name}: rerouting`
          actor.bubbleUntil = now + 1100
        }
      }

      if (!actor.targetPoint) {
        actor.mood = 'idle'
        this.refreshActorVisual(actor, deltaMs)
        continue
      }

      const dx = actor.targetPoint.x - actor.x
      const dy = actor.targetPoint.y - actor.y
      const dist = Math.hypot(dx, dy)

      if (dist < 0.18) {
        actor.x = actor.targetPoint.x
        actor.y = actor.targetPoint.y

        const target = actor.targetFurnitureId
          ? this.furniture.find((item) => item.data.id === actor.targetFurnitureId)
          : null

        if (target) {
          const occupiedBy = this.occupancy.get(target.data.id)
          const canOccupy = !target.data.is_occupiable || !occupiedBy || occupiedBy === actor.id
          if (canOccupy) {
            const task = toTaskKind(target.data.interaction)
            if (target.data.is_occupiable) {
              this.occupancy.set(target.data.id, actor.id)
            }
            actor.task = task
            actor.taskUntil = now + 2800 + Math.random() * 3500
            actor.nextDecisionAt = actor.taskUntil + 250
            actor.mood = taskToMood(task)
            actor.bubble = buildTaskBubble(actor.name, task)
            actor.bubbleUntil = now + 2100
            worldLogs.push(buildTaskLog(actor.name, target.data, task))
          } else {
            actor.targetPoint = null
            actor.targetFurnitureId = null
            actor.nextDecisionAt = now + 900
            actor.bubble = `${actor.name}: waiting`
            actor.bubbleUntil = now + 1200
          }
        } else {
          actor.targetPoint = null
          actor.nextDecisionAt = now + 850
          actor.mood = 'idle'
        }

        this.refreshActorVisual(actor, deltaMs)
        continue
      }

      const speed = NPC_SPEED_TILES_PER_SEC * deltaSeconds
      actor.x = clamp(actor.x + (dx / dist) * speed, 1.1, this.manifest.dimensions.width - 1.1)
      actor.y = clamp(actor.y + (dy / dist) * speed, 1.1, this.manifest.dimensions.height - 1.1)
      actor.dir = resolveDirection(dx, dy, actor.dir)
      actor.mood = 'walking'

      if (actor.bubble && actor.bubbleUntil < now) {
        actor.bubble = ''
      }

      this.refreshActorVisual(actor, deltaMs)
    }

    if (worldLogs.length) {
      worldLogs.forEach((line) => this.onWorldEvent?.(line))
    }
  }

  private updatePlayer(player: RuntimeActor, deltaSeconds: number, now: number): void {
    const desiredX = clamp(
      player.x + this.playerIntent.x * PLAYER_SPEED_TILES_PER_SEC * deltaSeconds,
      1.15,
      this.manifest.dimensions.width - 1.2
    )
    const desiredY = clamp(
      player.y + this.playerIntent.y * PLAYER_SPEED_TILES_PER_SEC * deltaSeconds,
      1.15,
      this.manifest.dimensions.height - 1.2
    )

    const xBlocked = this.isBlockedByWalls(desiredX, player.y) || this.isBlockedByFurniture(desiredX, player.y)
    const yBlocked = this.isBlockedByWalls(player.x, desiredY) || this.isBlockedByFurniture(player.x, desiredY)

    if (!xBlocked) player.x = desiredX
    if (!yBlocked) player.y = desiredY

    if (Math.abs(this.playerIntent.x) > 0 || Math.abs(this.playerIntent.y) > 0) {
      player.dir = resolveDirection(this.playerIntent.x, this.playerIntent.y, player.dir)
      player.mood = 'walking'
    } else {
      player.mood = 'idle'
    }

    if (player.bubbleUntil < now && player.bubble) {
      player.bubble = ''
    }
  }

  private pickFurnitureForTask(actor: RuntimeActor, task: TaskKind): RuntimeFurniture | null {
    const preferredInteractions =
      task === 'work'
        ? new Set(['work', 'library'])
        : task === 'rest'
          ? new Set(['rest'])
          : task === 'drink'
            ? new Set(['drink', 'snack'])
            : task === 'meeting'
              ? new Set(['meeting', 'planning'])
              : new Set([task])

    const candidates = this.furniture.filter((item) => preferredInteractions.has(String(item.data.interaction || '').toLowerCase()))
    if (!candidates.length) return null

    const sorted = [...candidates].sort((a, b) => scoreFurniture(actor, a, task, this.occupancy) - scoreFurniture(actor, b, task, this.occupancy))
    return sorted[0] || null
  }

  private isBlockedByWalls(x: number, y: number): boolean {
    return this.manifest.walls.some((wall: SimulatorWall) => pointInRect(x, y, wall))
  }

  private isBlockedByFurniture(x: number, y: number): boolean {
    return this.manifest.furniture.some((item: SimulatorFurniture) => {
      const padding = 0.1
      return x >= item.x - padding && x <= item.x + item.w + padding && y >= item.y - padding && y <= item.y + item.h + padding
    })
  }

  getCategoryColor(category: string): number {
    return pickBySeed(hashString(category), CATEGORY_BASE_COLORS)
  }
}
