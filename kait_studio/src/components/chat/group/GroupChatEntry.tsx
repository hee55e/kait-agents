import { lazy, Suspense, useCallback, useState } from 'react'
import { MessagesSquare } from 'lucide-react'
import { useTranslation } from '../../../locales'
import type { PendingGroupMessage, PendingGroupMessages } from './groupChatState'

const GroupChatDialog = lazy(() => import('./GroupChatDialog').then(module => ({ default: module.GroupChatDialog })))

export function GroupChatEntry({ userId }: { userId: string }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [pending, updatePending] = useState<PendingGroupMessages>(() => new Map())
  const setPending = useCallback((id: string, value?: PendingGroupMessage) => {
    updatePending(previous => {
      const next = new Map(previous)
      if (value) next.set(id, value)
      else next.delete(id)
      return next
    })
  }, [])
  return <>
    <button type="button" className="btn-secondary flex w-full items-center gap-2 text-left text-xs"
      aria-haspopup="dialog" aria-expanded={open} onClick={() => setOpen(true)}>
      <MessagesSquare size={15} aria-hidden="true" /> {t('groupChat.title')}
    </button>
    {open && <Suspense fallback={<p className="text-xs text-ide-muted" role="status">{t('groupChat.loading')}</p>}>
      <GroupChatDialog onClose={() => setOpen(false)} userId={userId} pending={pending} setPending={setPending} />
    </Suspense>}
  </>
}
