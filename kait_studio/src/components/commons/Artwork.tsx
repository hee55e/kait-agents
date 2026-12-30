import { useEffect, useMemo, useRef, useState, type MouseEvent } from 'react'
import { ImageOff, Play, Square, X } from 'lucide-react'
import type { Entry, Note } from '../../api/commonsApi'
import { Modal } from '../ui/Modal'
import { envelope, formatTime, melodyDuration, pitch } from './music'
import { useCommons } from './shared'

export function Melody({ notes, id }: { notes: Note[]; id: string }) {
  const { labelFor, instrument } = useCommons()
  const levels = useMemo(() => envelope(notes), [notes])
  const playing = instrument.state?.id === id && !instrument.state.single
  const duration = melodyDuration(notes)
  const elapsed = playing ? instrument.state?.time ?? 0 : 0
  return <button type="button" className="kc-melody" aria-label={labelFor(playing ? 'stop' : 'play')} aria-pressed={playing}
    onClick={() => playing ? instrument.stop() : void instrument.play(id, notes)}>
    <span className="kc-play">{playing ? <Square size={11} fill="currentColor" /> : <Play size={13} fill="currentColor" />}</span>
    <span className="kc-wave" aria-hidden="true">{levels.map((height, i) => <i key={i} className={i < levels.length * elapsed / duration ? 'kc-sounded' : ''} style={{ height }} />)}</span>
    <time>{formatTime(duration - elapsed)}</time>
  </button>
}

function useArtwork(id: string) {
  const { api } = useCommons()
  const [media, setMedia] = useState<{ id: string; url?: string; failed?: boolean }>()
  const [attempt, setAttempt] = useState(0)
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const abort = new AbortController()
    let src: string | undefined
    let started = false
    const load = async () => {
      if (started) return
      started = true
      try {
        const blob = await api.media(id, abort.signal)
        if (abort.signal.aborted) return
        src = URL.createObjectURL(blob)
        setMedia({ id, url: src })
      } catch { if (!abort.signal.aborted) setMedia({ id, failed: true }) }
    }
    const watch = typeof IntersectionObserver !== 'undefined' ? new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) { watch?.disconnect(); void load() }
    }, { rootMargin: '480px' }) : null
    if (watch && ref.current) watch.observe(ref.current)
    else void load()
    return () => { abort.abort(); watch?.disconnect(); if (src) URL.revokeObjectURL(src) }
  }, [id, api, attempt])
  return { ref, media: media?.id === id ? media : null, retry: () => { setMedia(undefined); setAttempt(i => i + 1) }, fail: () => setMedia({ id, failed: true }) }
}

function ImageViewer({ src, label, caption, close }: { src: string; label: string; caption: string; close: () => void }) {
  const { labelFor } = useCommons()
  const [zoom, setZoom] = useState(false)
  const pane = useRef<HTMLDivElement>(null)
  const toggle = (event: MouseEvent<HTMLButtonElement>) => {
    const box = event.currentTarget.getBoundingClientRect()
    const x = event.detail ? (event.clientX - box.left) / box.width : .5
    const y = event.detail ? (event.clientY - box.top) / box.height : .5
    setZoom(!zoom)
    if (!zoom) requestAnimationFrame(() => {
      const el = pane.current
      if (el) el.scrollTo(x * el.scrollWidth - el.clientWidth / 2, y * el.scrollHeight - el.clientHeight / 2)
    })
  }
  return <Modal open onClose={close} aria-label={label} size="full" mobileLayout="fullscreen" overlayClassName="kc-overlay" showCloseButton={false} className="kc-zoom">
    <button className="kc-zoom-close" type="button" aria-label={labelFor('close')} onClick={close}><X /></button>
    <div ref={pane} className="kc-pan">
      <button type="button" aria-pressed={zoom} aria-label={labelFor(zoom ? 'zoomOut' : 'zoomIn')} onClick={toggle}>
        <img src={src} alt={label} draggable={false} />
      </button>
    </div>
    {caption && <p>{caption}</p>}
  </Modal>
}
interface ArtProps {
  post: Entry
  track?: { id: string; notes: Note[] }
  onNote?: (x: number, y: number) => void
}
export function Artwork({ post, track, onNote }: ArtProps) {
  const { labelFor, instrument } = useCommons()
  const { media, retry, fail, ref } = useArtwork(post.id)
  const [big, setBig] = useState(false)
  const art = post.media!
  const src = media?.url
  const label = art.alt || labelFor('media')
  const choose = (event: MouseEvent<HTMLButtonElement>) => {
    if (!onNote) { setBig(true); return }
    if (event.detail === 0) { onNote(.5, .5); return }
    const box = event.currentTarget.getBoundingClientRect()
    onNote((event.clientX - box.left) / box.width, (event.clientY - box.top) / box.height)
  }
  const ratio = art.width && art.height ? `${art.width}/${art.height}` : undefined
  const selected = track && track.id === instrument.state?.id
  return <div ref={ref} className={'kc-art kc-' + art.kind}>
    {media?.failed ? <button type="button" className="kc-media-error" onClick={retry}><ImageOff size={17} />{labelFor('mediaError')} · {labelFor('retry')}</button>
      : !src ? <div className="kc-loading-art" style={{ aspectRatio: ratio }} aria-label={labelFor('loading')} />
      : art.kind === 'image' ? <>
        <div className="kc-stage" style={{ aspectRatio: ratio, maxWidth: art.width && art.height ? `min(100%, ${Math.round(72 * art.width / art.height)}dvh)` : undefined }}>
          <button type="button" className={'kc-image-button' + (onNote ? ' kc-writing' : '')} aria-label={labelFor(onNote ? 'addNote' : 'imageOpen')} onClick={choose}>
            <img src={src} alt={label} draggable={false} onError={fail} />
          </button>
          {track?.notes.map((note, i) => <button key={i} type="button" data-lit={!!selected && instrument.state?.active.includes(i)}
            style={{ left: `${note.x * 100}%`, top: `${note.y * 100}%` }} className={'kc-note' + (onNote ? ' kc-noting' : '')}
            aria-label={labelFor('note', { number: i + 1, pitch: pitch(note.midi) })}
            onClick={() => { void instrument.play(track.id, track.notes, i) }} />)}
        </div>
        {big && <ImageViewer src={src} label={label} caption={art.alt} close={() => setBig(false)} />}
      </> : <>
        {art.kind === 'audio' ? <audio aria-label={label} src={src} controls preload="metadata" onPlay={e => instrument.playClip(e.currentTarget)} onError={fail} />
          : <video aria-label={label} src={src} controls playsInline preload="metadata" onPlay={e => instrument.playClip(e.currentTarget)} onError={fail} />}
        {art.alt && <small>{art.alt}</small>}
      </>}
  </div>
}
