import { useEffect, useState } from 'react'

export interface UseMediaQueryOptions {
  defaultValue?: boolean
}

function resolveMatch(query: string, defaultValue: boolean): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return defaultValue
  }
  return window.matchMedia(query).matches
}

export function useMediaQuery(query: string, options: UseMediaQueryOptions = {}): boolean {
  const { defaultValue = false } = options
  const [matches, setMatches] = useState<boolean>(() => resolveMatch(query, defaultValue))

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
      setMatches(defaultValue)
      return undefined
    }

    const mediaQueryList = window.matchMedia(query)
    const handleChange = (event?: MediaQueryListEvent) => {
      setMatches(event?.matches ?? mediaQueryList.matches)
    }

    handleChange()

    if (typeof mediaQueryList.addEventListener === 'function') {
      mediaQueryList.addEventListener('change', handleChange)
      return () => {
        mediaQueryList.removeEventListener('change', handleChange)
      }
    }

    mediaQueryList.addListener(handleChange)
    return () => {
      mediaQueryList.removeListener(handleChange)
    }
  }, [defaultValue, query])

  return matches
}

export default useMediaQuery
