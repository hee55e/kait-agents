export const WELCOME_GRAPH_SHAPES = [
  'neural',
  'torus',
  'helix',
  'tesseract',
  'cat',
  'sphere',
  'network',
  'pyramid',
  'infinity',
] as const

export type ShapeType = (typeof WELCOME_GRAPH_SHAPES)[number]

export interface ShapePoint {
  x: number
  y: number
  z: number
}

export interface ShapeMorphProfile {
  edgeDistanceScale: number
  hubHaloScale: number
  hubLinkScale: number
  holdMotionScale: number
  packetSpawnScale: number
}

const SHAPE_MORPH_PROFILES: Record<ShapeType, ShapeMorphProfile> = {
  neural: { edgeDistanceScale: 0.92, hubHaloScale: 0.94, hubLinkScale: 0.96, holdMotionScale: 1.06, packetSpawnScale: 1.02 },
  torus: { edgeDistanceScale: 0.9, hubHaloScale: 0.9, hubLinkScale: 0.92, holdMotionScale: 1.08, packetSpawnScale: 1.02 },
  helix: { edgeDistanceScale: 0.89, hubHaloScale: 0.88, hubLinkScale: 0.9, holdMotionScale: 1.18, packetSpawnScale: 1.08 },
  tesseract: { edgeDistanceScale: 0.87, hubHaloScale: 0.85, hubLinkScale: 0.88, holdMotionScale: 0.98, packetSpawnScale: 0.94 },
  cat: { edgeDistanceScale: 0.9, hubHaloScale: 0.9, hubLinkScale: 0.9, holdMotionScale: 1.04, packetSpawnScale: 1.0 },
  sphere: { edgeDistanceScale: 0.91, hubHaloScale: 0.93, hubLinkScale: 0.94, holdMotionScale: 1.0, packetSpawnScale: 1.0 },
  network: { edgeDistanceScale: 0.84, hubHaloScale: 0.8, hubLinkScale: 0.74, holdMotionScale: 1.22, packetSpawnScale: 1.18 },
  pyramid: { edgeDistanceScale: 0.86, hubHaloScale: 0.84, hubLinkScale: 0.86, holdMotionScale: 0.96, packetSpawnScale: 0.94 },
  infinity: { edgeDistanceScale: 0.85, hubHaloScale: 0.82, hubLinkScale: 0.78, holdMotionScale: 1.24, packetSpawnScale: 1.14 },
}

function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value))
}

function finalizePoint(
  x: number,
  y: number,
  z: number,
  width: number,
  height: number,
  padding: number,
): ShapePoint {
  return {
    x: clamp(x, padding, Math.max(padding, width - padding)),
    y: clamp(y, padding, Math.max(padding, height - padding)),
    z: clamp(z, 0.08, 0.92),
  }
}

export function getShapeMorphProfile(type: ShapeType): ShapeMorphProfile {
  return SHAPE_MORPH_PROFILES[type]
}

export function getShuffledShapeSequence(random: () => number = Math.random): ShapeType[] {
  const shapes = [...WELCOME_GRAPH_SHAPES]
  for (let index = shapes.length - 1; index > 0; index -= 1) {
    const swapIndex = Math.floor(random() * (index + 1))
    ;[shapes[index], shapes[swapIndex]] = [shapes[swapIndex], shapes[index]]
  }
  return shapes
}

export function generateShape(type: ShapeType, count: number, width: number, height: number): ShapePoint[] {
  const points: ShapePoint[] = []
  const cx = width / 2
  const cy = height / 2
  const scale = Math.min(width, height) * 0.3
  const padding = Math.max(18, Math.min(width, height) * 0.07)

  for (let i = 0; i < count; i += 1) {
    let x = cx
    let y = cy
    let z = 0.5
    const t = i / count

    if (type === 'tesseract') {
      const axis = i % 3
      const edge1 = Math.floor(i / 3) % 2 === 0 ? -1 : 1
      const edge2 = Math.floor(i / 6) % 2 === 0 ? -1 : 1
      const slider = (Math.random() - 0.5) * 2

      let px = 0
      let py = 0
      let pz = 0
      if (axis === 0) {
        px = slider
        py = edge1
        pz = edge2
      }
      if (axis === 1) {
        px = edge1
        py = slider
        pz = edge2
      }
      if (axis === 2) {
        px = edge1
        py = edge2
        pz = slider
      }

      x = cx + px * scale * 0.85
      y = cy + py * scale * 0.85
      z = 0.5 + pz * 0.45
    } else if (type === 'helix') {
      const strand = i % 2
      const turnCount = 5
      const angle = t * Math.PI * 2 * turnCount
      const radius = scale * 0.45
      const heightOffset = (t - 0.5) * scale * 3.0

      const ox = Math.cos(angle + strand * Math.PI) * radius
      const oz = Math.sin(angle + strand * Math.PI) * radius
      const tilt = Math.PI / 4

      x = cx + (ox * Math.cos(tilt) - heightOffset * Math.sin(tilt))
      y = cy + (ox * Math.sin(tilt) + heightOffset * Math.cos(tilt))
      z = 0.5 + oz * 0.003
    } else if (type === 'neural') {
      const isLeft = i % 2 === 0
      const lobeCx = isLeft ? cx - scale * 0.6 : cx + scale * 0.6

      const u = Math.random()
      const v = Math.random()
      const theta = u * 2.0 * Math.PI
      const phi = Math.acos(2.0 * v - 1.0)
      const r = Math.cbrt(Math.random()) * scale * 0.7

      const px = r * Math.sin(phi) * Math.cos(theta)
      const py = r * Math.sin(phi) * Math.sin(theta)
      const pz = r * Math.cos(phi)

      x = lobeCx + px
      y = cy + py * 0.85
      z = 0.5 + (pz / scale) * 0.4
    } else if (type === 'torus') {
      const u = Math.random() * Math.PI * 2
      const v = Math.random() * Math.PI * 2
      const majorRadius = scale * 0.9
      const tubeRadius = scale * 0.35

      const px = (majorRadius + tubeRadius * Math.cos(v)) * Math.cos(u)
      const py = (majorRadius + tubeRadius * Math.cos(v)) * Math.sin(u)
      const pz = tubeRadius * Math.sin(v)

      const tiltX = Math.PI / 6
      const tiltY = -Math.PI / 8
      const rotYx = px * Math.cos(tiltY) - pz * Math.sin(tiltY)
      const rotYz = px * Math.sin(tiltY) + pz * Math.cos(tiltY)
      const rotXy = py * Math.cos(tiltX) - rotYz * Math.sin(tiltX)
      const rotXz = py * Math.sin(tiltX) + rotYz * Math.cos(tiltX)

      x = cx + rotYx
      y = cy + rotXy
      z = 0.5 + (rotXz / scale) * 0.3
    } else if (type === 'sphere') {
      const u = Math.random()
      const v = Math.random()
      const theta = u * 2.0 * Math.PI
      const phi = Math.acos(2.0 * v - 1.0)
      const r = scale * (0.85 + Math.random() * 0.15)

      const px = r * Math.sin(phi) * Math.cos(theta)
      const py = r * Math.sin(phi) * Math.sin(theta)
      const pz = r * Math.cos(phi)

      x = cx + px
      y = cy + py
      z = 0.5 + (pz / scale) * 0.5
    } else if (type === 'pyramid') {
      const nodesPerEdge = Math.ceil(count / 6)
      const edge = Math.floor(i / nodesPerEdge) % 6
      const progress = (i % nodesPerEdge) / nodesPerEdge
      const size = scale * 1.2

      const v0 = { x: 0, y: -size, z: 0 }
      const v1 = { x: -size * 0.866, y: size * 0.5, z: -size * 0.5 }
      const v2 = { x: size * 0.866, y: size * 0.5, z: -size * 0.5 }
      const v3 = { x: 0, y: size * 0.5, z: size }

      const edges = [
        [v0, v1],
        [v0, v2],
        [v0, v3],
        [v1, v2],
        [v2, v3],
        [v3, v1],
      ]

      const currentEdge = edges[edge] || edges[0]
      const px = currentEdge[0].x + (currentEdge[1].x - currentEdge[0].x) * progress
      const py = currentEdge[0].y + (currentEdge[1].y - currentEdge[0].y) * progress
      const pz = currentEdge[0].z + (currentEdge[1].z - currentEdge[0].z) * progress

      x = cx + px + (Math.random() - 0.5) * size * 0.1
      y = cy + py + (Math.random() - 0.5) * size * 0.1
      z = 0.5 + (pz / size) * 0.4
    } else if (type === 'infinity') {
      const angle = t * Math.PI * 2
      const radius = scale * 1.5
      const px = (radius * Math.cos(angle)) / (1 + Math.sin(angle) * Math.sin(angle))
      const py = (radius * Math.sin(angle) * Math.cos(angle)) / (1 + Math.sin(angle) * Math.sin(angle))
      const pz = Math.sin(angle * 2) * scale * 0.5

      x = cx + px + (Math.random() - 0.5) * scale * 0.15
      y = cy + py + (Math.random() - 0.5) * scale * 0.15
      z = 0.5 + (pz / scale) * 0.3
    } else if (type === 'network') {
      const clusterCount = 5
      const clusterIndex = i % clusterCount
      const clusterAngle = (clusterIndex / clusterCount) * Math.PI * 2
      const clusterDistance = scale * 0.95
      const clusterRadius = scale * 0.34
      const clusterCenterX = cx + Math.cos(clusterAngle) * clusterDistance
      const clusterCenterY = cy + Math.sin(clusterAngle) * clusterDistance * 0.72

      const r = Math.sqrt(Math.random()) * clusterRadius
      const a = Math.random() * Math.PI * 2
      x = clusterCenterX + Math.cos(a) * r
      y = clusterCenterY + Math.sin(a) * r
      z = 0.3 + Math.random() * 0.4
    } else if (type === 'cat') {
      const feature = i % 10
      const catScale = scale * 0.8

      if (feature < 4) {
        const angle = Math.random() * Math.PI * 2
        x = cx + Math.cos(angle) * catScale
        y = cy + Math.sin(angle) * catScale
        z = 0.5 + Math.cos(angle) * 0.1
      } else if (feature < 6) {
        const isLeft = feature === 4
        const earBaseX = cx + (isLeft ? -1 : 1) * catScale * 0.6
        const earBaseY = cy - catScale * 0.7
        const earTipX = cx + (isLeft ? -1.2 : 1.2) * catScale * 0.8
        const earTipY = cy - catScale * 1.5
        const side = Math.random()

        if (side < 0.5) {
          x = earBaseX + (earTipX - earBaseX) * (side * 2)
          y = earBaseY + (earTipY - earBaseY) * (side * 2)
        } else {
          const outerBaseX = cx + (isLeft ? -1.1 : 1.1) * catScale * 0.2
          x = outerBaseX + (earTipX - outerBaseX) * ((side - 0.5) * 2)
          y = cy - catScale * 0.9 + (earTipY - (cy - catScale * 0.9)) * ((side - 0.5) * 2)
        }
        z = 0.55
      } else if (feature < 8) {
        const isLeft = feature === 6
        const whiskerBaseX = cx + (isLeft ? -1 : 1) * catScale * 0.4
        const whiskerBaseY = cy + catScale * 0.1
        const whiskerAngle = (isLeft ? Math.PI : 0) + (Math.random() - 0.5) * 0.5
        const whiskerLength = catScale * (0.5 + Math.random() * 0.8)

        x = whiskerBaseX + Math.cos(whiskerAngle) * whiskerLength
        y = whiskerBaseY + Math.sin(whiskerAngle) * whiskerLength
        z = 0.45
      } else {
        const part = Math.random()
        if (part < 0.4) {
          x = cx - catScale * 0.4 + (Math.random() - 0.5) * catScale * 0.2
          y = cy - catScale * 0.2 + (Math.random() - 0.5) * catScale * 0.1
          z = 0.6
        } else if (part < 0.8) {
          x = cx + catScale * 0.4 + (Math.random() - 0.5) * catScale * 0.2
          y = cy - catScale * 0.2 + (Math.random() - 0.5) * catScale * 0.1
          z = 0.6
        } else {
          x = cx + (Math.random() - 0.5) * catScale * 0.15
          y = cy + catScale * 0.2 + (Math.random() - 0.5) * catScale * 0.1
          z = 0.65
        }
      }
    }

    points.push(finalizePoint(x, y, z, width, height, padding))
  }

  return points
}
