import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import useStore from '../../../../stores/useStore'
import { reasoningTranslator, reasoningUnits, type ReasoningTranslator } from './reasoningTranslation'

export function useReasoningTranslation(source: string, completed: boolean, service: ReasoningTranslator = reasoningTranslator) {
  const enabled = useStore(state => state.reasoningKoreanTranslation)
  const setEnabled = useStore(state => state.setReasoningKoreanTranslation)
  const status = useSyncExternalStore(service.subscribe, service.snapshot, service.snapshot)
  const [original, setOriginal] = useState(false)
  const [projection, setProjection] = useState<{ source: string; values: Map<string, string> }>({ source: '', values: new Map() })
  const revision = useRef({ source: '', controller: new AbortController() })
  const units = useMemo(() => reasoningUnits(source, completed), [source, completed])
  useEffect(() => {
    if (enabled) void service.check()
  }, [enabled, service])
  useEffect(() => () => { revision.current.controller.abort() }, [])
  useEffect(() => {
    const previous = revision.current
    if (!source.startsWith(previous.source) || previous.controller.signal.aborted || !enabled || original) {
      previous.controller.abort()
      revision.current = { source, controller: new AbortController() }
    } else previous.source = source
    if (!enabled || original || !service.isReady) return
    let active = true
    const signal = revision.current.controller.signal
    // Bounded lookahead feeds local batches; results publish independently in source positions.
    // Native services retain their serial transport. Cached prefixes never trigger inference again.
    void (async () => {
      const eligible = units.filter(unit => unit.eligible)
      for (let offset = 0; offset < eligible.length; offset += 16) {
        if (!active || signal.aborted) return
        await Promise.all(eligible.slice(offset, offset + 16).map(async unit => {
          const translated = await service.translate(unit.original, signal)
          if (!active || signal.aborted || translated === unit.original) return
          setProjection(current => {
            const values = new Map(source.startsWith(current.source) ? current.values : [])
            values.set(unit.original, translated)
            while (values.size > 256) values.delete(values.keys().next().value!)
            return { source, values }
          })
        }))
      }
    })()
    return () => { active = false }
  }, [source, units, enabled, original, service, status])
  const display = enabled && !original && source.startsWith(projection.source)
    ? units.map(unit => projection.values.get(unit.original) ?? unit.original).join('') : source
  const initialize = useCallback(() => service.initialize(), [service])
  return { display, enabled, setEnabled, original, toggleOriginal: () => setOriginal(value => !value), status, initialize, local: service.isLocal }
}
