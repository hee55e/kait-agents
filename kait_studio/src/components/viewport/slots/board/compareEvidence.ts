import type { BoardFrame, BoardSummary } from './boardTypes'

export const CHAT_COMPARE_EVIDENCE = 'chat_compare_evidence.v1'
const uuid = '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
const uuidPattern = new RegExp(`^${uuid}$`)
const portfolioPattern = new RegExp(`^/api/v1/ai/instances/(${uuid})/portfolio/assets/(${uuid})$`)
const sha256 = /^[0-9a-f]{64}$/
const rasterTypes = ['image/jpeg', 'image/png', 'image/webp', 'image/gif']

export function isEvidenceId(value: unknown): value is string {
  return typeof value === 'string' && value.length === 36 && uuidPattern.test(value)
}

export function parsePrivatePortfolioRef(value: unknown) {
  if (typeof value !== 'string') return null
  const match = portfolioPattern.exec(value)
  return match?.[0] === value ? { aiId: match[1], assetId: match[2] } : null
}

export function isOwnUnboundBoard(board: BoardSummary, userId: string): boolean {
  return isEvidenceId(board.board_id) && board.user_id === userId && board.scope === 'user'
    && board.session_id === null && board.ai_instance_id === null && board.project_id === null
}

export interface CompareEvidenceItem {
  ref: string
  asset_id: string
  version: string
  media_type: string
  label: string
}

function readItem(value: unknown, aiId: string): CompareEvidenceItem | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const item = value as Record<string, unknown>
  const { ref, asset_id, version, media_type, label } = item
  const path = parsePrivatePortfolioRef(ref)
  if (typeof ref !== 'string' || typeof asset_id !== 'string' || !path || path.aiId !== aiId || path.assetId !== asset_id
    || typeof version !== 'string' || version.length !== 71 || !version.startsWith('sha256:') || !sha256.test(version.slice(7))
    || typeof media_type !== 'string' || !rasterTypes.includes(media_type)
    || typeof label !== 'string' || !label.trim()) return null
  return { ref, asset_id, version, media_type, label }
}

export function readCompareEvidence(frame: BoardFrame): [CompareEvidenceItem, CompareEvidenceItem] | null {
  if (frame.frame_type !== 'custom' || frame.custom_type !== CHAT_COMPARE_EVIDENCE) return null
  const source = frame.content
  if (!source || !isEvidenceId(source.ai_instance_id) || !isEvidenceId(source.session_id) || !isEvidenceId(source.message_id)
    || typeof source.block_index !== 'number' || !Number.isSafeInteger(source.block_index) || source.block_index < 0
    || typeof source.block_sha256 !== 'string' || source.block_sha256.length !== 64 || !sha256.test(source.block_sha256)
    || !Array.isArray(source.items) || source.items.length !== 2) return null
  const left = readItem(source.items[0], source.ai_instance_id)
  const right = readItem(source.items[1], source.ai_instance_id)
  return left && right && left.ref !== right.ref ? [left, right] : null
}
