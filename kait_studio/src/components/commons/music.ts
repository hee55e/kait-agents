import { useCallback, useEffect, useRef, useState } from 'react'
import type { Note } from '../../api/commonsApi'

const clamp = (v: number) => Math.max(0, Math.min(1, v))
const scale = [43, 48, 50, 52, 55, 57, 60, 62, 64, 67, 69, 72, 74, 76, 79]
export function noteFromPoint(x: number, y: number, at: number): Note {
  return { x: clamp(x), y: clamp(y), at, midi: scale[Math.round((1 - clamp(y)) * (scale.length - 1))] }
}
export function melodyDuration(notes: Note[]) { return ((notes.at(-1)?.at ?? 0) + 1800) / 1000 }
export function formatTime(seconds: number) {
  const s = Math.max(0, Math.round(seconds))
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}
export function pitch(midi: number) {
  return ['C', 'C♯', 'D', 'D♯', 'E', 'F', 'F♯', 'G', 'G♯', 'A', 'A♯', 'B'][midi % 12] + (Math.floor(midi / 12) - 1)
}

// Generate a score's envelope, not a random decorative waveform.
export function envelope(notes: Note[], count = 76) {
  const total = melodyDuration(notes)
  return Array.from({ length: count }, (_, i) => {
    const at = (i + .5) * total / count
    const energy = notes.reduce((sum, n) => {
      const t = at - n.at / 1000
      return sum + (t >= 0 && t < 1.8 ? Math.exp(-t * 2.8) * (1 + Math.cos(t * n.midi) * .26) : 0)
    }, 0)
    return 3 + Math.round(Math.min(1, energy) * 21)
  })
}

function sound(context: AudioContext, output: AudioNode, note: Note, start: number, level: number) {
  const hz = 440 * 2 ** ((note.midi - 69) / 12)
  const onset = start + note.at / 1000
  ;[1, 2, 3.01].forEach((partial, i) => {
    const oscillator = context.createOscillator()
    const gain = context.createGain()
    oscillator.frequency.value = hz * partial
    const amplitude = [.11, .025, .009][i] * (hz < 200 ? 1.4 : 1) * level
    gain.gain.setValueAtTime(0, onset)
    gain.gain.linearRampToValueAtTime(amplitude, onset + .014)
    gain.gain.exponentialRampToValueAtTime(.00004, onset + [1.77, .93, .34][i])
    oscillator.connect(gain).connect(output)
    oscillator.onended = () => { oscillator.disconnect(); gain.disconnect() }
    oscillator.start(onset)
    oscillator.stop(onset + 1.8)
  })
}

export type Playback = { id: string; time: number; active: number[]; single: boolean }
export function useInstrument(onError: () => void) {
  const audio = useRef<AudioContext | null>(null)
  const clip = useRef<HTMLMediaElement | null>(null)
  const output = useRef<GainNode | null>(null)
  const frame = useRef(0)
  const generation = useRef(0)
  const [state, setState] = useState<Playback | null>(null)
  const silence = useCallback(() => {
    ++generation.current
    clip.current?.pause()
    clip.current = null
    cancelAnimationFrame(frame.current)
    output.current?.disconnect()
    output.current = null
  }, [])
  const stop = useCallback(() => { silence(); setState(null) }, [silence])
  const playClip = useCallback((element: HTMLMediaElement) => {
    if (element.paused || clip.current === element) return
    stop()
    clip.current = element
  }, [stop])
  useEffect(() => () => {
    silence()
    void audio.current?.close().catch(() => undefined)
    audio.current = null
  }, [silence])
  const play = useCallback(async (id: string, score: Note[], single?: number) => {
    stop()
    if (!score.length) return
    const run = generation.current
    try {
      const ctx = audio.current ??= new AudioContext()
      if (ctx.state === 'suspended') await ctx.resume()
      if (run !== generation.current || ctx.state === 'closed') return
      const master = output.current = ctx.createGain()
      master.connect(ctx.destination)
      const notes = single === undefined ? score : [{ ...score[single], at: 0 }]
      const density = Math.max(...notes.map(n => notes.filter(m => Math.abs(n.at - m.at) < 700).length))
      const start = ctx.currentTime + .025
      for (const note of notes) sound(ctx, master, note, start, Math.min(1, 3 / density))
      const duration = melodyDuration(notes)
      let last = -1
      const tick = () => {
        if (run !== generation.current) return
        const time = Math.max(0, ctx.currentTime - start)
        if (time >= duration) { stop(); return }
        if (time - last >= .04) {
          last = time
          const active = notes.flatMap((n, i) => time * 1000 >= n.at && time * 1000 < n.at + 460 ? [single ?? i] : [])
          setState({ id, active, time, single: single !== undefined })
        }
        frame.current = requestAnimationFrame(tick)
      }
      tick()
    } catch {
      if (run === generation.current) { stop(); onError() }
    }
  }, [stop, onError])
  return { state, stop, play, playClip }
}
export type Instrument = ReturnType<typeof useInstrument>
