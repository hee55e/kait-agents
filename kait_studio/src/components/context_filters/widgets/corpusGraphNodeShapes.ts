/**
 * Node silhouettes for the corpus graph — the single source for both surfaces.
 *
 * The canvas paints them via `Path2D` and the legend/inspector render the exact
 * same path data as SVG. Keeping one definition matters: the previous canvas
 * folder and legend folder were drawn by separate hand-written code and had
 * visibly drifted apart.
 *
 * Geometry is authored in a unit box where 1 == the node's radius, so a shape is
 * drawn with `translate(x, y)` + `scale(radius, radius)`.
 *
 * Silhouette is the channel that carries node *type* (hue carries projection —
 * see `corpusGraphPalette`), so the five shapes have to stay separable at the
 * ~4-10px radii this view actually renders at. That rules out fine interior
 * detail and rules in distinct outlines.
 */

export type CorpusNodeShapeKey = 'module' | 'memory' | 'folder' | 'tag' | 'default'

export const CORPUS_NODE_SHAPE_KEYS: readonly CorpusNodeShapeKey[] = [
  'module',
  'memory',
  'folder',
  'tag',
  'default',
]

export const resolveNodeShapeKey = (nodeType: string): CorpusNodeShapeKey => {
  if (nodeType === 'folder') return 'folder'
  if (nodeType === 'memory') return 'memory'
  if (nodeType === 'tag') return 'tag'
  if (nodeType === 'module' || nodeType === 'concept') return 'module'
  return 'default'
}

/*
 * Proportions below were taken from the Heroicons v2 *solid* set (MIT, Tailwind
 * Labs) measured via `getBBox`, not estimated by eye:
 *
 *   book-open  aspect 1.106, two subpaths      bookmark  aspect 0.846
 *   folder     aspect 1.167, two plates        tag       aspect 1.000
 *
 * The curves here are drawn for this view's constraints (filled silhouettes read
 * at 4-10px, five shapes that must stay mutually distinct) rather than copied.
 */

/**
 * Open book, drawn as two separate pages. The gap between them is real negative
 * space — the single fused outline it replaces collapsed into an indistinct blob
 * because a hairline gutter disappears at node size.
 */
const MODULE_PATH =
  'M -0.10 -0.70 C -0.34 -0.84 -0.66 -0.90 -0.92 -0.85 '
  + 'C -0.96 -0.84 -0.98 -0.80 -0.98 -0.76 L -0.98 0.56 '
  + 'C -0.98 0.62 -0.93 0.67 -0.87 0.66 C -0.63 0.62 -0.34 0.64 -0.10 0.76 Z '
  + 'M 0.10 -0.70 C 0.34 -0.84 0.66 -0.90 0.92 -0.85 '
  + 'C 0.96 -0.84 0.98 -0.80 0.98 -0.76 L 0.98 0.56 '
  + 'C 0.98 0.62 0.93 0.67 0.87 0.66 C 0.63 0.62 0.34 0.64 0.10 0.76 Z'

/**
 * Bookmark — "something kept", which is what a memory record is, and the one
 * silhouette in this set that survives at four pixels. Widened to the reference
 * aspect (0.85 vs the 0.73 it was) and the foot notch made shallower, which is
 * what the previous version got wrong.
 */
const MEMORY_PATH =
  'M -0.83 -0.72 C -0.83 -0.86 -0.72 -0.96 -0.58 -0.96 L 0.58 -0.96 '
  + 'C 0.72 -0.96 0.83 -0.86 0.83 -0.72 L 0.83 0.86 '
  + 'C 0.83 0.95 0.74 0.98 0.68 0.93 L 0 0.50 L -0.68 0.93 '
  + 'C -0.74 0.98 -0.83 0.95 -0.83 0.86 Z'

/**
 * Folder at the reference 1.167 aspect, with the corner radius roughly doubled.
 * The front-plate seam is carried by the glyph rather than a second subpath, so
 * the silhouette stays one clean outline.
 */
const FOLDER_PATH =
  'M -0.98 -0.52 C -0.98 -0.70 -0.85 -0.84 -0.67 -0.84 L -0.28 -0.84 '
  + 'C -0.18 -0.84 -0.09 -0.79 -0.03 -0.71 L 0.10 -0.53 L 0.72 -0.53 '
  + 'C 0.87 -0.53 0.98 -0.41 0.98 -0.26 L 0.98 0.58 '
  + 'C 0.98 0.73 0.87 0.84 0.72 0.84 L -0.72 0.84 '
  + 'C -0.87 0.84 -0.98 0.73 -0.98 0.58 Z'

/**
 * Label/tag. Kept horizontal rather than the reference's 45-degree rotation —
 * a diagonal wastes bounding box, which matters when hundreds of these are packed
 * into a band — but the shoulders and point are rounded off the same way.
 */
const TAG_PATH =
  'M -0.86 -0.62 C -0.98 -0.62 -1.04 -0.52 -1.04 -0.42 L -1.04 0.42 '
  + 'C -1.04 0.52 -0.98 0.62 -0.86 0.62 L 0.30 0.62 '
  + 'C 0.40 0.62 0.50 0.58 0.57 0.50 L 0.94 0.12 '
  + 'C 1.01 0.05 1.01 -0.05 0.94 -0.12 L 0.57 -0.50 '
  + 'C 0.50 -0.58 0.40 -0.62 0.30 -0.62 Z'

/**
 * Circle as explicit path data so every shape shares one representation. Four
 * quarter-arcs approximated with the standard 0.5523 cubic control constant.
 */
const CIRCLE_PATH =
  'M 0 -1 C 0.5523 -1 1 -0.5523 1 0 C 1 0.5523 0.5523 1 0 1 '
  + 'C -0.5523 1 -1 0.5523 -1 0 C -1 -0.5523 -0.5523 -1 0 -1 Z'

export const CORPUS_NODE_SHAPE_PATHS: Record<CorpusNodeShapeKey, string> = {
  module: MODULE_PATH,
  memory: MEMORY_PATH,
  folder: FOLDER_PATH,
  tag: TAG_PATH,
  default: CIRCLE_PATH,
}

/**
 * Half-extent of each silhouette along x and y, in radius units. Used to keep
 * collision radius and label placement honest for the non-circular shapes.
 */
export const CORPUS_NODE_SHAPE_EXTENTS: Record<CorpusNodeShapeKey, { x: number; y: number }> = {
  module: { x: 0.98, y: 0.9 },
  memory: { x: 0.83, y: 0.98 },
  folder: { x: 0.98, y: 0.84 },
  tag: { x: 1.04, y: 0.62 },
  default: { x: 1, y: 1 },
}

/**
 * Interior marks, drawn as strokes on top of the silhouette. Kept to one or two
 * strokes each so they still read once the node is only a few pixels across.
 */
export const CORPUS_NODE_GLYPH_PATHS: Record<CorpusNodeShapeKey, string | null> = {
  // One rule per page. The pages are already separate subpaths, so no gutter mark
  // is needed — the negative space does that job.
  module: 'M -0.74 -0.30 L -0.28 -0.24 M 0.28 -0.24 L 0.74 -0.30',
  // Two written rules on the bookmark face.
  memory: 'M -0.44 -0.46 L 0.44 -0.46 M -0.44 -0.10 L 0.20 -0.10',
  // Front-plate seam, sitting just under the tab like the reference folder.
  folder: 'M -0.78 -0.16 L 0.80 -0.16',
  // Tag eyelet.
  tag: 'M -0.78 0 C -0.78 -0.09 -0.71 -0.16 -0.62 -0.16 C -0.53 -0.16 -0.46 -0.09 -0.46 0 '
    + 'C -0.46 0.09 -0.53 0.16 -0.62 0.16 C -0.71 0.16 -0.78 0.09 -0.78 0 Z',
  default: null,
}

/** Glyph marks that should be filled rather than stroked. */
export const CORPUS_NODE_GLYPH_FILLED: Record<CorpusNodeShapeKey, boolean> = {
  module: false,
  memory: false,
  folder: false,
  tag: false,
  default: false,
}

type Path2DConstructor = new (path?: string) => Path2D

const shapeCache = new Map<CorpusNodeShapeKey, Path2D | null>()
const glyphCache = new Map<CorpusNodeShapeKey, Path2D | null>()

const createPath = (data: string | null): Path2D | null => {
  if (!data) return null
  const ctor = (globalThis as { Path2D?: Path2DConstructor }).Path2D
  if (!ctor) return null
  try {
    return new ctor(data)
  } catch {
    return null
  }
}

/**
 * `Path2D` objects are built once and reused for every draw call. Beyond keeping
 * the geometry in one place this is also cheaper than re-issuing a dozen
 * `moveTo`/`quadraticCurveTo` calls per node per frame.
 */
export const getNodeShapePath = (key: CorpusNodeShapeKey): Path2D | null => {
  if (shapeCache.has(key)) return shapeCache.get(key) ?? null
  const path = createPath(CORPUS_NODE_SHAPE_PATHS[key])
  shapeCache.set(key, path)
  return path
}

export const getNodeGlyphPath = (key: CorpusNodeShapeKey): Path2D | null => {
  if (glyphCache.has(key)) return glyphCache.get(key) ?? null
  const path = createPath(CORPUS_NODE_GLYPH_PATHS[key])
  glyphCache.set(key, path)
  return path
}

export const resetCorpusNodeShapeCaches = (): void => {
  shapeCache.clear()
  glyphCache.clear()
}
