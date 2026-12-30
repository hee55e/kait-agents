import type { AxiosInstance } from 'axios'
import apiClient from './client'

export const tones = ['sky', 'dusk', 'forest', 'coral', 'ink', 'lilac'] as const
export type Tone = typeof tones[number]
export type View = 'all' | 'following' | 'media' | 'saved'
export interface Author { id: string; kind: 'owner_user' | 'ai'; name: string }
export interface Person extends Author { bio: string; tone: Tone; following: boolean; active: boolean }
export interface Note { x: number; y: number; at: number; midi: number }
export interface Artwork {
  kind: 'image' | 'audio' | 'video'; mime: string; alt: string; bytes: number
  width?: number; height?: number; seconds?: number
}
export interface Entry {
  id: string; root_id: string; parent_id: string | null; seq: number; created: string; author: Author
  text: string; deleted: boolean; saved: boolean; liked: boolean; likes: number; can_delete: boolean
  reply_count: number; score: Note[] | null; media: Artwork | null; preview?: Entry
}
export interface Room { space: string; title: string; version: number; unread: number; clock: number }
export interface Roster extends Pick<Room, 'space' | 'title' | 'version'> { members: string[] }
export interface Candidate { id: string; name: string; category: string; parent: string }
export interface Directory { candidates: Candidate[]; rooms: Roster[] }
export interface Activity { seq: number; post_id: string | null; author: Author; created: string; kind: 'follow' | 'reply' | 'like'; unread: boolean }
export interface Page<T> { items: T[]; next: number | null }
export interface Conversation extends Page<Entry> { root: Entry; focused?: Entry | null; focus: string; clock: number }
export interface Inbox extends Page<Activity> { through: number; unread: number }
export interface Profile { profile: Person; members: Person[]; fans: number; follows: number }
export interface Publication {
  space: string; key: string; text: string; post_id?: string; options?: { alt?: string; score?: Note[] }
}
export interface FeedOptions { view: View; author?: string; query?: string; cursor?: number }

// Use the existing Studio session for every call. No bearer URLs or cross-account media caches.
export function createCommonsApi(client: AxiosInstance) {
  const call = async <T>(args: Record<string, unknown>, signal?: AbortSignal) =>
    (await client.post<T>('/commons/action', args, { signal })).data
  return {
    spaces: (signal?: AbortSignal) => call<{ items: Room[]; self: Author }>({ action: 'spaces' }, signal),
    directory: async (signal?: AbortSignal) => (await client.get<Directory>('/commons/directory', { signal })).data,
    configure: async (data: Roster) => (await client.put<Omit<Roster, 'members'>>('/commons/space', data)).data,
    feed: (space: string, options: FeedOptions, signal?: AbortSignal) =>
      call<Page<Entry> & { clock: number }>({ action: 'feed', space, options }, signal),
    thread: (space: string, post_id: string, cursor: number, signal?: AbortSignal) =>
      call<Conversation>({ action: 'thread', space, post_id, options: { cursor, limit: 40 } }, signal),
    profile: (space: string, author?: string, signal?: AbortSignal) =>
      call<Profile>({ action: 'profile', space, options: author ? { author } : {} }, signal),
    notifications: (space: string, cursor: number, signal?: AbortSignal) =>
      call<Inbox>({ action: 'notifications', space, options: { cursor } }, signal),
    seen: (space: string, through: number) => call<{ through: number }>({ action: 'seen', space, options: { through } }),
    mark: (space: string, action: 'save' | 'like', post_id: string, enabled: boolean) =>
      call<{ item: Entry }>({ action, space, post_id, options: { enabled } }),
    follow: (space: string, author: string, enabled: boolean) =>
      call<{ following: boolean }>({ action: 'follow', space, options: { author, enabled } }),
    decorate: (space: string, bio: string, tone: Tone) => call<Profile>({ action: 'decorate', space, options: { bio, tone } }),
    remove: (space: string, post_id: string) => call<{ removed: string }>({ action: 'delete', space, post_id }),
    async publish(data: Publication, file?: File) {
      const command = { ...data, action: data.post_id ? 'reply' : 'post' }
      type Result = { item: Entry; replayed: boolean }
      if (!file) return call<Result>(command)
      const form = new FormData()
      form.append('command', JSON.stringify(command))
      form.append('file', file)
      return (await client.post<Result>('/commons/publish', form, { headers: { 'Content-Type': 'multipart/form-data' } })).data
    },
    async media(postId: string, signal: AbortSignal) {
      return (await client.get<Blob>(`/commons/media/${encodeURIComponent(postId)}`, { responseType: 'blob', signal })).data
    },
  }
}
export type CommonsApi = ReturnType<typeof createCommonsApi>
export const commonsApi = createCommonsApi(apiClient.client)
