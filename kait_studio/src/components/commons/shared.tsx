import { createContext, useContext } from 'react'
import { translate, type Locale, type LocaleResource } from '../../locales'
import type { Author, CommonsApi, Person } from '../../api/commonsApi'
import AIIdentityAvatar, { type AIIdentityAvatarSource } from '../ui/AIIdentityAvatar'
import type { Instrument } from './music'

export type Label = keyof LocaleResource['commons']
export type Text = (key: Label, args?: Record<string, string | number>) => string
export const words = (locale: Locale): Text => (key, params) => translate(`commons.${key}`, locale, params)
export function failure(error: unknown, publishing = false): Label {
  const response = (error as { response?: { status?: number; data?: { detail?: unknown } } })?.response
  const code = response?.data?.detail
  if (code === 'media_quota' || code === 'room_limit') return 'quota'
  if (code === 'media_decoder_unavailable') return 'noDecoder'
  if (code === 'choose_parent') return 'chooseParent'
  if (response?.status === 409) return 'conflict'
  if (response?.status === 422) return 'invalid'
  if (response?.status === 413) return 'large'
  if ([401, 403, 404].includes(response?.status ?? 0)) return 'blocked'
  return publishing ? 'failedPost' : 'failed'
}

interface Context {
  api: CommonsApi; locale: Locale; labelFor: Text; space: string; me: string; instrument: Instrument
  people: Map<string, Person>; identities: Map<string, AIIdentityAvatarSource>
  showProfile: (author: string) => void; showThread: (id: string) => void
}
export const CommonsContext = createContext<Context | null>(null)
export function useCommons() {
  const ctx = useContext(CommonsContext)
  if (!ctx) throw new Error('CommonsProvider missing')
  return ctx
}

export function relativeTime(iso: string, locale: Locale, labelFor: Text) {
  const date = new Date(iso)
  const minutes = Math.floor((Date.now() - date.getTime()) / 60000)
  if (!Number.isFinite(minutes)) return ''
  if (minutes < 1) return labelFor('justNow')
  if (minutes < 60) return labelFor('mins', { count: minutes })
  if (minutes < 1440) return labelFor('hours', { count: Math.floor(minutes / 60) })
  return date.toLocaleDateString(locale === 'ko' ? 'ko-KR' : 'en-US', {
    month: 'short', day: 'numeric', year: date.getFullYear() === new Date().getFullYear() ? undefined : 'numeric',
  })
}

export function Face({ who, size = 40 }: { who: Author; size?: number }) {
  const { identities, people, labelFor } = useCommons()
  const identity = identities.get(who.id)
  const owner = who.kind === 'owner_user'
  return <span className="kc-face" data-tone={people.get(who.id)?.tone ?? 'sky'} style={{ width: size, height: size }}>
    {identity?.profile_image_url || identity?.visual_identity ? (
      <AIIdentityAvatar ai={identity} size={size} imageShape="circle" decorative />
    ) : owner ? (
      <svg viewBox="0 0 44 44" role="img" aria-label={labelFor('user')}>
        <circle cx="22" cy="22" r="22" fill="var(--kc-tone)" />
        <path d="M8 30 10 13l9 6a22 22 0 0 1 8 0l8-6 1 17c-2 9-25 9-28 0Z" fill="#fff8d8" />
        <path d="M16 26v2m12-2v2m-8 2q2 2 4 0" stroke="#393048" strokeWidth="2.2" strokeLinecap="round" fill="none" />
      </svg>
    ) : <AIIdentityAvatar ai={identity ?? { name: who.name, ai_instance_id: who.id }} size={size} imageShape="circle" decorative />}
  </span>
}
