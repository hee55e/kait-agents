/**
 * SegmentStylesProvider - Injects user's custom segment styles into the document
 *
 * This component should be placed near the root of the app to ensure
 * custom CSS is applied globally before any segments are rendered.
 *
 * It doesn't render any visible UI - just manages the style injection.
 */
import { useEffect } from 'react'
import useSegmentStyles from '../../hooks/useSegmentStyles'

function SegmentStylesProvider(): null {
  // This hook handles fetching styles from API and injecting CSS into document.head
  // The CSS injection happens in the hook's useEffect, so we just need to call it.
  useSegmentStyles()

  // No UI to render
  return null
}

export default SegmentStylesProvider
