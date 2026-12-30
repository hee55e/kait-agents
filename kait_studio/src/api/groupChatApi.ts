import { z } from 'zod'
import apiClient from './client'

const root = '/world-sessions'
const roomPath = (id: string) => `${root}/${encodeURIComponent(id)}`
const participantSchema = z.object({
  participant_id: z.string(), participant_type: z.string(), display_name: z.string(),
  avatar_url: z.string().nullish(), role: z.string().nullish(),
})
const summarySchema = z.object({
  session_id: z.string(), name: z.string(), owner_id: z.string(),
  session_type: z.string(), session_metadata: z.record(z.string(), z.unknown()).nullish(),
  is_active: z.boolean().optional(),
})
const roomSchema = summarySchema.extend({ participants: z.array(participantSchema) })
const messageSchema = z.object({
  id: z.number().int(), sender_id: z.string(), sender_type: z.string(), sender_name: z.string().nullish(),
  content: z.object({ text: z.string() }), timestamp: z.string(), target_id: z.string().nullish(),
})
const statusSchema = z.enum(['idle', 'queued', 'running', 'completed', 'stopped', 'failed'])
const turnSchema = z.object({ turn_id: z.string().nullable(), status: statusSchema, error: z.string().nullish() })
const submittedTurnSchema = turnSchema.extend({ turn_id: z.string().min(1) })
export type GroupSummary = z.infer<typeof summarySchema>
export type GroupRoom = z.infer<typeof roomSchema>
export type GroupMessage = z.infer<typeof messageSchema>
export type GroupTurn = z.infer<typeof turnSchema>
export interface GroupTurnInput { message_content: string; client_message_id: string; target_id?: string }
export const groupAiLimit = 8
export const groupMessageLimit = 4000

function isGroup(room: GroupSummary) {
  return room.session_type === 'private' && room.is_active !== false && room.session_metadata?.group_chat_version === 1
}

function requireGroup(room: GroupRoom, id?: string) {
  if (!isGroup(room) || (id && room.session_id !== id)) throw new Error('Unexpected group room response')
  return room
}

const http = apiClient.client
export class GroupChatVersionError extends Error {}

async function supportsGroupChat(signal?: AbortSignal) {
  const { data } = await http.get(`${root}/health`, { signal })
  return data?.group_chat_version === 1
}

async function requireGroupChat() {
  if (!await supportsGroupChat()) throw new GroupChatVersionError('Group chat server update required')
}

export const groupChatApi = {
  supportsGroupChat,
  async list(signal?: AbortSignal) {
    const { data } = await http.get(root, { signal })
    return z.array(summarySchema).parse(data).filter(isGroup)
  },
  async create(name: string, participantIds: string[]) {
    await requireGroupChat()
    const { data } = await http.post(root, { name, session_type: 'private', participant_ids: participantIds })
    const room = requireGroup(roomSchema.parse(data))
    const returnedIds = new Set(room.participants.filter(p => p.participant_type === 'ai').map(p => p.participant_id))
    if (returnedIds.size !== participantIds.length || participantIds.some(id => !returnedIds.has(id))) {
      throw new Error('Group members were not created atomically')
    }
    return room
  },
  async room(id: string, signal?: AbortSignal) {
    const { data } = await http.get(roomPath(id), { signal })
    return requireGroup(roomSchema.parse(data), id)
  },
  async addAi(id: string, participantId: string) {
    await requireGroupChat()
    await http.post(`${roomPath(id)}/participants/ai`, { participant_id: participantId })
  },
  async history(id: string, signal?: AbortSignal, beforeId?: number) {
    const { data } = await http.get(`${roomPath(id)}/history`, { params: { limit: 80, ...(beforeId === undefined ? {} : { before_id: beforeId }) }, signal })
    return z.array(messageSchema).parse(data).sort((a, b) => a.id - b.id)
  },
  async send(id: string, input: GroupTurnInput) {
    await requireGroupChat()
    const { data } = await http.post(`${roomPath(id)}/group-turns`, input)
    return submittedTurnSchema.parse(data)
  },
  async current(id: string, signal?: AbortSignal) {
    const { data } = await http.get(`${roomPath(id)}/group-turns/current`, { signal })
    return turnSchema.parse(data)
  },
  async stop(id: string, turnId: string) {
    await requireGroupChat()
    const { data } = await http.post(`${roomPath(id)}/group-turns/stop`, { turn_id: turnId })
    return turnSchema.parse(data)
  },
}
