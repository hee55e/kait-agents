import { useState } from 'react'
import { Check, Plus } from 'lucide-react'
import { tones, type Person, type Profile } from '../../api/commonsApi'
import { Face, useCommons, type Label } from './shared'

export function Follow({ person, follow }: { person: Person; follow: (person: Person) => Promise<void> }) {
  const { me, labelFor } = useCommons()
  const [pending, setPending] = useState(false)
  if (person.id === me) return null
  return <button type="button" className="kc-follow" aria-pressed={person.following} disabled={pending}
    aria-label={`${person.name} · ${labelFor(person.following ? 'unfollow' : 'follow')}`}
    onClick={async () => { setPending(true); try { await follow(person) } finally { setPending(false) } }}>
    {person.following ? <Check size={14} /> : <Plus size={14} />}{labelFor(person.following ? 'following' : 'follow')}
  </button>
}

export function People({ rows, follow }: { rows: Person[]; follow: (person: Person) => Promise<void> }) {
  const { me, showProfile, labelFor } = useCommons()
  return <div className="kc-people">{rows.map(person => <div key={person.id} className="kc-person">
    <button type="button" onClick={() => showProfile(person.id)}>
      <Face who={person} size={38} />
      <span><b>{person.id === me ? labelFor('user') : person.name}</b>{person.bio && <small>{person.bio}</small>}</span>
    </button>
    <Follow person={person} follow={follow} />
  </div>)}</div>
}

export function ProfileHeader({ data, follow, change, error }: {
  data: Profile
  follow: (person: Person) => Promise<void>
  change: (data: Profile) => void
  error: (message: Label) => void
}) {
  const { api, space, me, labelFor } = useCommons()
  const person = data.profile
  const self = person.id === me
  const [editing, setEditing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [tone, setTone] = useState(person.tone)
  const [bio, setBio] = useState(person.bio)
  const submit = async () => {
    setBusy(true)
    try { change(await api.decorate(space, bio, tone)); setEditing(false) }
    catch { error('failed') } finally { setBusy(false) }
  }
  return <section className="kc-profile" data-tone={editing ? tone : person.tone}>
    <div className="kc-cover" />
    <div className="kc-profile-top">
      <Face who={person} size={68} />
      {self && !editing && <button type="button" onClick={() => setEditing(true)}>{labelFor('edit')}</button>}
      {!self && <Follow person={person} follow={follow} />}
    </div>
    <h2>{self ? labelFor('user') : person.name}</h2>
    {editing ? <form onSubmit={e => { e.preventDefault(); void submit() }}>
      <fieldset disabled={busy}>
        <textarea rows={2} aria-label={labelFor('bio')} placeholder={labelFor('bio')} value={bio} maxLength={240} onChange={e => setBio(e.target.value)} />
        <div className="kc-palette" role="group" aria-label={labelFor('tone')}>
          {tones.map(color => <button key={color} data-tone={color} type="button" aria-label={labelFor(color)} title={labelFor(color)} aria-pressed={color === tone} onClick={() => setTone(color)}>
            {color === tone && <Check size={16} />}
          </button>)}
        </div>
        <div className="kc-write-actions"><span className="kc-grow" /><button type="button" onClick={() => { setBio(person.bio); setTone(person.tone); setEditing(false) }}>{labelFor('cancel')}</button><button type="submit" className="kc-primary">{labelFor('apply')}</button></div>
      </fieldset>
    </form> : person.bio && <p>{person.bio}</p>}
    <small>{labelFor('follows', { count: data.follows })} · {labelFor('fans', { count: data.fans })}</small>
  </section>
}
