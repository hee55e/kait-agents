import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { ImagePlus, Minus, Music2, Plus, Undo2, X } from 'lucide-react'
import type { Entry, Note, Publication } from '../../api/commonsApi'
import { Artwork, Melody } from './Artwork'
import { noteFromPoint, pitch } from './music'
import { Face, failure, useCommons, type Label } from './shared'

interface Props {
  target?: Entry
  tune: boolean
  onTune: (enabled: boolean) => void
  onPosted: (entry: Entry) => void
  onDirty: (dirty: boolean) => void
  cancel?: () => void
  focus?: boolean
}

function Attachment({ file, clear }: { file: File; clear: () => void }) {
  const { labelFor } = useCommons()
  const [url, setUrl] = useState('')
  useEffect(() => {
    const src = URL.createObjectURL(file)
    setUrl(src)
    return () => URL.revokeObjectURL(src)
  }, [file])
  return <div className="kc-attachment">
    {file.type.startsWith('image/') ? <img src={url || undefined} alt={file.name} /> : <span>{file.name}</span>}
    <button type="button" aria-label={labelFor('removeFile')} onClick={clear}><X size={16} /></button>
  </div>
}

function Notation({ target, notes, change }: { target?: Entry; notes: Note[]; change: (notes: Note[]) => void }) {
  const { instrument, labelFor } = useCommons()
  const [spacing, setSpacing] = useState(440)
  const last = notes.at(-1)
  const end = last ? last.at + spacing : 0
  const add = (x: number, y: number) => {
    if (notes.length >= 48 || end > 30000) return
    const next = [...notes, noteFromPoint(x, y, end)]
    change(next)
    void instrument.play('editor', next, next.length - 1)
  }
  const shift = (delta: number) => {
    if (!last) return
    const next = [...notes.slice(0, -1), { ...last, midi: Math.min(88, Math.max(36, last.midi + delta)) }]
    change(next)
    void instrument.play('editor', next, next.length - 1)
  }
  return <div className="kc-notation">
    {target?.media?.kind === 'image' && <>
      <p>{labelFor('tap')}</p>
      <Artwork post={target} track={{ id: 'editor', notes }} onNote={add} />
    </>}
    <div className="kc-keys" aria-label={labelFor('addNote')}>
      {Array.from({ length: 8 }, (_, i) => {
        const y = 1 - (i + 3) / 14
        return <button key={i} type="button" onClick={() => add((i + .5) / 8, y)}>{pitch(noteFromPoint(0, y, 0).midi)}</button>
      })}
    </div>
    <div className="kc-timing">
      <label>{labelFor('timed')} <select value={spacing} onChange={e => setSpacing(Number(e.target.value))}>
        {[0, 220, 440, 660, 880].map(n => <option key={n} value={n}>{n} ms</option>)}
      </select></label>
      {last && <>
        <button type="button" aria-label="−1" disabled={last.midi <= 36} onClick={() => shift(-1)}><Minus size={14} /></button>
        <output>{pitch(last.midi)}</output>
        <button type="button" aria-label="+1" disabled={last.midi >= 88} onClick={() => shift(1)}><Plus size={14} /></button>
        <button type="button" aria-label={labelFor('undo')} title={labelFor('undo')} onClick={() => { instrument.stop(); change(notes.slice(0, -1)) }}><Undo2 size={16} /></button>
      </>}
    </div>
    {(notes.length >= 48 || end > 30000) && <small>{labelFor('noteLimit')}</small>}
    {notes.length > 0 && <Melody id="editor" notes={notes} />}
  </div>
}

export function Composer({ target, tune, onTune, onPosted, onDirty, cancel, focus }: Props) {
  const { api, space, me, people, labelFor, instrument } = useCommons()
  const fileInput = useRef<HTMLInputElement>(null)
  const editor = useRef<HTMLTextAreaElement>(null)
  const attempt = useRef<{ data: Publication; file?: File } | undefined>(undefined)
  const [busy, setBusy] = useState(false)
  const [text, setText] = useState('')
  const [file, setFile] = useState<File>()
  const [alt, setAlt] = useState('')
  const [notes, setNotes] = useState<Note[]>([])
  const [error, setError] = useState<Label>()
  const [expanded, setExpanded] = useState(!!target || !!focus)
  const dirty = !!(text || file || notes.length)
  const valid = !!(text.trim() || file || notes.length)
  const owner = people.get(me) ?? { id: me, name: labelFor('user'), kind: 'owner_user' as const }
  useEffect(() => { onDirty(dirty) }, [dirty, onDirty])
  useEffect(() => { if (focus && !tune) editor.current?.focus() }, [focus, tune])
  const edit = () => { attempt.current = undefined; setError(undefined) }
  const updateFile = (value?: File) => {
    edit(); setAlt('')
    if (value && value.size > 16 * 1024 * 1024) { setError('large'); return }
    setFile(value); setExpanded(true)
  }
  const toggleMusic = () => {
    if (notes.length && !window.confirm(labelFor('discard'))) return
    edit(); instrument.stop(); onTune(!tune); setNotes([]); setExpanded(true)
  }
  const publish = async (event: FormEvent) => {
    event.preventDefault()
    if (!valid || busy) return
    const request = attempt.current ?? {
      data: { key: crypto.randomUUID(), space, text: text.trim(), ...(target ? { post_id: target.id } : {}),
        ...(notes.length ? { options: { score: notes } } : file ? { options: { alt: alt.trim() } } : {}) }, file,
    }
    attempt.current = request
    setBusy(true); setError(undefined)
    try {
      const { item } = await api.publish(request.data, request.file)
      attempt.current = undefined
      instrument.stop(); setText(''); setFile(undefined); setNotes([]); onTune(false); setAlt(''); setExpanded(false)
      onDirty(false); onPosted(item)
    } catch (e) { setError(failure(e, true)) } finally { setBusy(false) }
  }
  const keyboard = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (!e.nativeEvent.isComposing && (e.ctrlKey || e.metaKey) && e.key === 'Enter') e.currentTarget.form?.requestSubmit()
  }
  const place = labelFor(target ? 'replyPlaceholder' : 'placeholder')
  return <form className={'kc-composer' + (expanded ? ' kc-expanded' : '')} onSubmit={publish}>
    <Face who={owner} size={target ? 32 : 38} />
    <fieldset disabled={busy}>
      <div className="kc-write-row">
        <textarea ref={editor} aria-label={place} placeholder={place} maxLength={4000} rows={expanded ? 2 : 1} value={text}
          onChange={e => { edit(); setText(e.target.value) }} onFocus={() => setExpanded(true)} onKeyDown={keyboard} />
        {!expanded && <button type="button" aria-label={labelFor('attach')} onClick={() => fileInput.current?.click()}><ImagePlus size={20} /></button>}
      </div>
      <input ref={fileInput} type="file" hidden accept="image/jpeg,image/png,image/webp,audio/wav,audio/mpeg,video/mp4,video/webm,.wav,.mp3"
        onChange={e => { const next = e.target.files?.[0]; if (next) updateFile(next); e.target.value = '' }} />
      {file && <><Attachment file={file} clear={() => updateFile()} />
        <input className="kc-input" maxLength={320} placeholder={labelFor('altPlaceholder')} aria-label={labelFor('alt')} value={alt} onChange={e => { edit(); setAlt(e.target.value) }} /></>}
      {tune && <Notation target={target} notes={notes} change={value => { edit(); setNotes(value) }} />}
      {error && <p role="alert">{labelFor(error)}</p>}
      {(expanded || error) && <div className="kc-write-actions">
        {!tune && <button type="button" title={labelFor('fileHint')} aria-label={labelFor('attach')} onClick={() => fileInput.current?.click()}><ImagePlus size={20} /></button>}
        {!file && <button type="button" title={labelFor('makeTune')} aria-label={labelFor('makeTune')} aria-pressed={tune} onClick={toggleMusic}><Music2 size={19} /></button>}
        <span className="kc-grow" />
        {text.length >= 3600 && <small>{4000 - text.length}</small>}
        {cancel && <button type="button" onClick={cancel}>{labelFor('cancel')}</button>}
        <button type="submit" className="kc-primary" disabled={!valid || busy}>{labelFor(busy ? 'working' : error === 'failedPost' ? 'replay' : target ? 'reply' : 'post')}</button>
      </div>}
    </fieldset>
  </form>
}
