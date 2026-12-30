import { useMemo, useState, type FormEvent } from 'react'
import { createRoot } from 'react-dom/client'
import axios from 'axios'
import ProjectsWorkspace from './workspaces/ProjectsWorkspace'
import './index.css'

const invite = new URLSearchParams(window.location.hash.slice(1)).get('invite')
if (invite) window.history.replaceState(null, '', window.location.pathname)

function Preview() {
  const [enrolling, setEnrolling] = useState(Boolean(invite))
  const [email, setEmail] = useState('')
  const [token, setToken] = useState('')
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  const api = useMemo(() => {
    const client = axios.create({ baseURL: '/api/v1', timeout: 15000, headers: { Authorization: `Bearer ${token}` } })
    client.interceptors.response.use(undefined, error => {
      if (error.response?.status === 401) setToken('')
      return Promise.reject(error)
    })
    return client
  }, [token])

  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const fields = new FormData(form)
    setWorking(true)
    setError('')
    try {
      if (enrolling) {
        const { data } = await axios.post<{ username: string }>('/api/v1/auth/enroll', {
          code: invite, password: String(fields.get('password') ?? ''),
        }, { timeout: 15000 })
        form.reset()
        setEmail(data.username)
        setEnrolling(false)
        return
      }
      const { data } = await axios.post<{ access_token: string }>('/api/v1/auth/login', new URLSearchParams({
        username: String(fields.get('username') ?? ''), password: String(fields.get('password') ?? ''),
      }), { timeout: 15000 })
      form.reset()
      setToken(data.access_token)
    } catch {
      setError(enrolling ? '계정을 설정하지 못했어요. 링크가 만료됐거나 이미 사용됐는지 확인해 주세요.' : '로그인하지 못했어요. 이메일, 비밀번호, 연결 상태를 확인해 주세요.')
    } finally { setWorking(false) }
  }

  if (token) return <ProjectsWorkspace api={api} previewExit={() => setToken('')} />
  return <main className="projects-workspace"><div className="projects-shell">
    <header className="projects-heading"><h1>KAIT Studio · 프로젝트</h1><p>{enrolling ? '처음 방문이네요. 앞으로 사용할 비밀번호를 직접 정하세요.' : '초대받은 KAIT 계정으로 로그인하세요.'}</p></header>
    <form className="projects-form" onSubmit={login}>
      {!enrolling && <><label htmlFor="preview-email">이메일</label><input name="username" id="preview-email" type="email" autoComplete="username" defaultValue={email} required /></>}
      <label htmlFor="preview-password">비밀번호</label><input name="password" id="preview-password" type="password" autoComplete={enrolling ? "new-password" : "current-password"} minLength={enrolling ? 12 : undefined} maxLength={enrolling ? 72 : undefined} required />
      <button className="projects-primary" disabled={working}>{working ? '처리 중…' : enrolling ? '비밀번호 설정' : '로그인'}</button>
      {error && <p role="alert">{error}</p>}
    </form>
  </div></main>
}

createRoot(document.getElementById('root')!).render(<Preview />)
