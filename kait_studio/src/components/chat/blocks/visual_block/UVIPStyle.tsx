/**
 * VisualBlock UVIPStyle - UVIP Visual Block Renderer wrapper
 *
 * Delegates to the main VisualBlockRenderer which has its own
 * component registry (image_carousel, data_table, chart, etc.)
 */
import { memo } from 'react'
import VisualBlockRenderer from '../../../visual/VisualBlockRenderer'

/** Block props */
export interface UVIPStyleProps {
  block: Record<string, unknown>
}

function UVIPStyle({ block }: UVIPStyleProps) {
  return <VisualBlockRenderer block={block as { component: string; [key: string]: unknown }} />
}

export default memo(UVIPStyle)
