import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { isAxiosError } from 'axios'
import ProjectGraphDraft from './ProjectGraphDraft'
import './projectsWorkspace.css'

export interface ProjectApi {
  get<T>(path: string, config?: { signal?: AbortSignal }): Promise<{ data: T }>
  post<T>(path: string, body?: unknown): Promise<{ data: T }>
  put<T>(path: string, body?: unknown): Promise<{ data: T }>
  patch<T>(path: string, body?: unknown): Promise<{ data: T }>
  delete<T>(path: string): Promise<{ data: T }>
}

type MemberRole = 'manager' | 'member'
type Project = { project_id: string; name: string; role: MemberRole | 'owner' }
type Invite = { project_id: string; project_name: string; invitation_id: string; role: MemberRole; expires_at: string }
type Access = {
  members: { user_id: string; username: string | null; role: MemberRole; account_active: boolean }[]
  invitations: { invitation_id: string; invitee_user_id: string; role: MemberRole; expires_at: string }[]
  recent_activity: { event_id: string; actor_user_id: string; subject_user_id: string | null; action: string; created_at: string }[]
}
const roles = { owner: '소유자', manager: '부관리자', member: '팀원' } as const
const activities: Record<string, string> = {
  'project.created': '프로젝트 생성', 'invitation.created': '초대 발송', 'invitation.accepted': '초대 수락',
  'member.role.manager': '부관리자로 변경', 'member.role.member': '팀원으로 변경', 'member.revoked': '접근 권한 회수',
  'graph.saved': '그래프 저장',
}
const base = '/projects'
const date = (value: string) => new Date(value).toLocaleString('ko-KR', { dateStyle: 'medium', timeStyle: 'short' })
const errorMessage = (error: unknown) => {
  const code = isAxiosError(error) ? error.response?.status : undefined
  if (code === 404) return '요청한 항목을 찾을 수 없어요. 계정 ID와 현재 접근 권한을 확인해 주세요.'
  if (code === 409) return '이미 이 프로젝트에 참여 중인 계정이에요.'
  if (code === 422) return '입력 형식을 확인해 주세요.'
  return '요청을 완료하지 못했어요. 연결 상태를 확인하고 다시 시도해 주세요.'
}

export default function ProjectsWorkspace({ api, previewExit }: { api: ProjectApi; previewExit?: () => void }) {
  const [projects, setProjects] = useState<Project[]>([])
  const [inbox, setInbox] = useState<Invite[]>([])
  const [selected, setSelected] = useState('')
  const [accountId, setAccountId] = useState('')
  const [access, setAccess] = useState<{ id: string; data: Access }>()
  const [name, setName] = useState('')
  const [invitee, setInvitee] = useState('')
  const [role, setRole] = useState<MemberRole>('member')
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [status, setStatus] = useState('')
  const [confirmRevoke, setConfirmRevoke] = useState<string>()
  const locked = useRef(false)
  const current = projects.find(p => p.project_id === selected)
  const ownerId = current?.role === 'owner' ? current.project_id : undefined
  const panel = access && access.id === ownerId ? access.data : undefined

  const refresh = useCallback(async (signal?: AbortSignal) => {
    const [p, i] = await Promise.all([api.get<Project[]>(base, { signal }), api.get<Invite[]>(`${base}/invitations`, { signal })])
    setProjects(p.data)
    setInbox(i.data)
    setSelected(previous => p.data.some(value => value.project_id === previous) ? previous : p.data[0]?.project_id ?? '')
  }, [api])
  const refreshPanel = useCallback(async (id: string, signal?: AbortSignal) => {
    const result = await api.get<Access>(`${base}/${id}/access`, { signal })
    if (!signal?.aborted) setAccess({ id, data: result.data })
  }, [api])
  useEffect(() => {
    const controller = new AbortController()
    void refresh(controller.signal).catch(error => { if (!controller.signal.aborted) setError(errorMessage(error)) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [refresh])
  useEffect(() => {
    const controller = new AbortController()
    void api.get<{ user_id: string }>('/auth/me', { signal: controller.signal }).then(({ data }) => {
      if (!controller.signal.aborted) setAccountId(data.user_id)
    }).catch(() => { /* The account ID is an optional invitation convenience. */ })
    return () => controller.abort()
  }, [api])
  useEffect(() => {
    // A tab can outlive membership. Reconcile on return and periodically while visible.
    const controller = new AbortController()
    let checking = false
    const check = async () => {
      if (document.visibilityState !== 'visible' || locked.current || checking) return
      checking = true
      try { await refresh(controller.signal) }
      catch (error) { if (!controller.signal.aborted) setError(errorMessage(error)) }
      finally { checking = false }
    }
    window.addEventListener('focus', check)
    document.addEventListener('visibilitychange', check)
    const timer = window.setInterval(check, 5000)
    return () => {
      controller.abort()
      window.clearInterval(timer)
      window.removeEventListener('focus', check)
      document.removeEventListener('visibilitychange', check)
    }
  }, [refresh])
  useEffect(() => {
    if (!ownerId) return
    const controller = new AbortController()
    void refreshPanel(ownerId, controller.signal).catch(error => { if (!controller.signal.aborted) setError(errorMessage(error)) })
    return () => controller.abort()
  }, [ownerId, refreshPanel])

  async function run(action: () => Promise<void>, message: string) {
    if (locked.current) return
    locked.current = true
    setBusy(true)
    setError('')
    setStatus('')
    try { await action(); setStatus(message) }
    catch (error) { setError(errorMessage(error)) }
    finally { locked.current = false; setBusy(false) }
  }
  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!name.trim()) return
    void run(async () => {
      const result = await api.post<Project>(base, { name: name.trim() })
      setName('')
      await refresh()
      setSelected(result.data.project_id)
    }, '프로젝트를 만들었어요.')
  }
  function invite(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!ownerId || !invitee.trim()) return
    void run(async () => {
      await api.post(`${base}/${ownerId}/invitations`, { invitee_user_id: invitee.trim(), role })
      setInvitee('')
      await refreshPanel(ownerId)
    }, '초대를 보냈어요. 상대방의 프로젝트 화면에 표시됩니다.')
  }

  return <main className="projects-workspace" lang="ko">
    <header className="projects-top">{previewExit ? <><strong>KAIT Studio · 프로젝트</strong><button onClick={previewExit}>로그아웃</button></> : <><a href="/?workspace=studio">KAIT Studio</a><span>워크스페이스</span></>}</header>
    <div className="projects-shell">
      <header className="projects-heading"><h1>프로젝트</h1><p>함께 일할 계정을 초대하고, 프로젝트에 접근할 수 있는 사람을 관리하세요.</p></header>
      {error && <p role="alert" className="projects-alert">{error} <button disabled={busy} onClick={() => void run(async () => { await refresh(); if (ownerId) await refreshPanel(ownerId) }, '목록을 새로고침했어요.')}>새로고침</button></p>}
      <p role="status" className="projects-status">{loading ? '프로젝트를 불러오는 중…' : status}</p>
      <div className="projects-columns">
        <aside aria-label="프로젝트와 초대">
          <div className="projects-detail-heading"><h2>내 프로젝트</h2><button disabled={busy} onClick={() => void run(async () => { await refresh(); if (ownerId) await refreshPanel(ownerId) }, '프로젝트와 초대를 새로고침했어요.')}>새로고침</button></div>
          {accountId && <details className="projects-account"><summary>내 계정 ID</summary><p>초대를 받으려면 이 ID를 소유자에게 알려주세요.</p><code>{accountId}</code> <button disabled={busy} onClick={() => void run(() => navigator.clipboard.writeText(accountId), '계정 ID를 복사했어요.')}>복사</button></details>}
          {!loading && projects.length === 0 && <p>아직 참여 중인 프로젝트가 없어요.</p>}
          <ul className="projects-list">{projects.map(p => <li key={p.project_id}>
            <button className="projects-choice" aria-current={selected === p.project_id ? 'true' : undefined} disabled={busy} onClick={() => { setSelected(p.project_id); setConfirmRevoke(undefined) }}>
              <span>{p.name}</span><small>{roles[p.role]}</small>
            </button>
          </li>)}</ul>
          {!previewExit && <form onSubmit={create} className="projects-form">
            <label htmlFor="project-name">새 프로젝트 이름</label>
            <input id="project-name" value={name} required maxLength={120} onChange={event => setName(event.target.value)} />
            <button disabled={busy || !name.trim()}>프로젝트 만들기</button>
          </form>}
          <section className="projects-section"><h2>받은 초대 <small>{inbox.length}</small></h2>
            {!loading && inbox.length === 0 && <p>대기 중인 초대가 없어요.</p>}
            <ul className="projects-list">{inbox.map(item => <li key={item.invitation_id} className="projects-row">
              <div><strong>{item.project_name}</strong><small>{roles[item.role]} · {date(item.expires_at)} 만료</small></div>
              <button disabled={busy} onClick={() => void run(async () => {
                await api.post(`${base}/${item.project_id}/invitations/${item.invitation_id}/accept`)
                await refresh(); setSelected(item.project_id)
              }, '초대를 수락했어요.')}>수락</button>
            </li>)}</ul>
          </section>
        </aside>
        {current && <article className="projects-detail" aria-label="선택한 프로젝트">
          <div className="projects-detail-heading"><h2>{current.name}</h2><span>{roles[current.role]}</span></div>
          <ProjectGraphDraft api={api} key={current.project_id} projectId={current.project_id} canEdit={current.role !== 'member'} />
          {ownerId ? <>
            <section className="projects-section"><h3>멤버 초대</h3>
              <p>상대가 자기 KAIT 계정으로 로그인한 뒤 받은 초대에서 수락해야 참여할 수 있어요.</p>
              <form className="projects-form" onSubmit={invite}>
                <label htmlFor="project-invitee">초대할 KAIT 계정 ID</label>
                <input id="project-invitee" value={invitee} required spellCheck={false} onChange={event => setInvitee(event.target.value)} />
                <label htmlFor="project-role">초대 역할</label>
                <select id="project-role" value={role} onChange={event => setRole(event.target.value as MemberRole)}><option value="member">팀원</option><option value="manager">부관리자</option></select>
                <button className="projects-primary" disabled={busy || !invitee.trim()}>초대 보내기</button>
              </form>
            </section>
            {!panel ? <p>권한 정보를 불러오고 있어요.</p> : <>
              <section className="projects-section"><h3>참여 중인 멤버</h3>
                {!panel.members.length && <p>아직 초대를 수락한 멤버가 없어요.</p>}
                <ul className="projects-list">{panel.members.map(member => <li key={member.user_id} className="projects-row">
                  <div><strong>{member.username || member.user_id}</strong><small>{roles[member.role]}{!member.account_active && ' · 비활성 계정'}</small></div>
                  <div className="projects-actions">
                    {confirmRevoke === member.user_id ? <><span>접근을 회수할까요?</span><button disabled={busy} onClick={() => void run(async () => {
                      await api.delete(`${base}/${ownerId}/members/${member.user_id}`); setConfirmRevoke(undefined); await refreshPanel(ownerId)
                    }, '접근을 회수했어요.')}>회수 확인</button><button disabled={busy} onClick={() => setConfirmRevoke(undefined)}>취소</button></> : <>
                      <button disabled={busy} onClick={() => void run(async () => {
                        await api.patch(`${base}/${ownerId}/members/${member.user_id}`, { role: member.role === 'manager' ? 'member' : 'manager' }); await refreshPanel(ownerId)
                      }, '역할을 변경했어요.')}>{member.role === 'manager' ? '팀원으로 변경' : '부관리자로 변경'}</button>
                      <button disabled={busy} onClick={() => setConfirmRevoke(member.user_id)}>회수</button>
                    </>}
                  </div>
                </li>)}</ul>
              </section>
              <section className="projects-section"><h3>수락 대기 중</h3>
                {!panel.invitations.length && <p>대기 중인 초대가 없어요.</p>}
                <ul className="projects-list">{panel.invitations.map(item => <li className="projects-row" key={item.invitation_id}>
                  <div>{item.invitee_user_id}<small>{roles[item.role]} · {date(item.expires_at)} 만료</small></div>
                  <button disabled={busy} onClick={() => void run(async () => {
                    await api.delete(`${base}/${ownerId}/members/${item.invitee_user_id}`); await refreshPanel(ownerId)
                  }, '초대를 취소했어요.')}>초대 취소</button>
                </li>)}</ul>
              </section>
              <section className="projects-section"><h3>최근 활동</h3><ul className="projects-list">{panel.recent_activity.map(item => <li className="projects-row" key={item.event_id}>
                <div><strong>{activities[item.action] || item.action}</strong><small>{date(item.created_at)} · 실행 계정 {item.actor_user_id}{item.subject_user_id && ` · 대상 ${item.subject_user_id}`}</small></div>
              </li>)}</ul></section>
            </>}
          </> : <p>이 프로젝트에 참여 중이에요. 멤버와 초대는 프로젝트 소유자가 관리합니다.</p>}
        </article>}
      </div>
    </div>
  </main>
}
