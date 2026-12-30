import { useEffect, useState, type FormEvent } from 'react'
import { isAxiosError } from 'axios'
import type { ProjectApi } from './ProjectsWorkspace'

type GraphRun = { run_id: string; revision: number; status: 'queued' | 'succeeded' | 'denied' | 'invalid'; output_text: string | null }
type GraphDraft = { revision: number; graph: { kind: 'text_pipeline'; prefix: string; suffix: string } | null }

export default function ProjectGraphDraft({ api, projectId, canEdit }: { api: ProjectApi; projectId: string; canEdit: boolean }) {
  const path = `/projects/${projectId}/graph`
  const [revision, setRevision] = useState<number>()
  const [prefix, setPrefix] = useState('')
  const [suffix, setSuffix] = useState('')
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const [input, setInput] = useState('')
  const [run, setRun] = useState<GraphRun>()
  const [runBusy, setRunBusy] = useState(false)
  const [runError, setRunError] = useState('')
  const [retryPoll, setRetryPoll] = useState(0)
  const queuedId = run?.status === 'queued' ? run.run_id : undefined
  const runPath = `/projects/${projectId}/runs`
  useEffect(() => {
    if (!queuedId || !canEdit) return
    const controller = new AbortController()
    let timer: number | undefined
    const poll = async () => {
      try {
        const { data } = await api.get<GraphRun>(`${runPath}/${queuedId}`, { signal: controller.signal })
        if (controller.signal.aborted) return
        setRun(data)
        if (data.status === 'queued') timer = window.setTimeout(poll, 1600)
      } catch {
        if (!controller.signal.aborted) setRunError('실행 상태를 읽지 못했어요. 접근 권한을 확인하거나 상태를 다시 불러오세요.')
      }
    }
    timer = window.setTimeout(poll, 700)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [api, canEdit, queuedId, retryPoll, runPath])

  async function startRun(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canEdit || !revision || runBusy || queuedId) return
    setRunBusy(true)
    setRunError('')
    setRun(undefined)
    try {
      const { data } = await api.post<GraphRun>(runPath, { run_id: crypto.randomUUID(), revision, input_text: input })
      setRun(data)
    } catch {
      setRunError('실행 요청을 확인하지 못했어요. 이 환경에서 테스트 실행이 활성화되어 있는지와 접근 권한을 확인해 주세요.')
    } finally { setRunBusy(false) }
  }
  useEffect(() => {
    const controller = new AbortController()
    void api.get<GraphDraft>(path, { signal: controller.signal }).then(({ data }) => {
      if (controller.signal.aborted) return
      setRevision(data.revision)
      setPrefix(data.graph?.prefix ?? '')
      setSuffix(data.graph?.suffix ?? '')
    }).catch(() => {
      if (!controller.signal.aborted) setError('그래프를 불러오지 못했어요. 접근 권한과 연결 상태를 확인해 주세요.')
    })
    return () => controller.abort()
  }, [api, path, refresh])

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canEdit || revision === undefined || busy) return
    setBusy(true)
    setError('')
    setMessage('')
    try {
      const { data } = await api.put<GraphDraft>(path, {
        expected_revision: revision, graph: { kind: 'text_pipeline', prefix, suffix },
      })
      setRevision(data.revision)
      setMessage(`버전 ${data.revision}으로 저장했어요.`)
    } catch (cause) {
      const status = isAxiosError(cause) ? cause.response?.status : undefined
      if (status === 409) {
        setError('다른 멤버가 먼저 저장했어요. 지금 입력은 남아 있어요. 필요한 내용을 복사한 뒤 최신 버전을 불러와 주세요.')
      } else {
        setError('저장하지 못했어요. 현재 접근 권한과 연결 상태를 확인해 주세요.')
      }
    } finally { setBusy(false) }
  }

  return <section className="projects-section" aria-label="프로젝트 그래프">
    <div className="projects-detail-heading"><h3>프로젝트 그래프</h3><small>{revision === undefined ? '' : revision ? `버전 ${revision}` : '미저장'}</small></div>
    <p>텍스트 입력 → 앞뒤 문구 추가 → 출력</p>
    {error && <p role="alert" className="projects-alert">{error} <button type="button" disabled={busy} onClick={() => {
      setError(''); setMessage(''); setRevision(undefined); setRefresh(n => n + 1)
    }}>최신 버전 불러오기</button></p>}
    {revision === undefined ? (!error && <p role="status">그래프를 불러오는 중…</p>) : <form className="projects-form" onSubmit={save}>
      <label htmlFor="graph-prefix">앞 문구</label><input id="graph-prefix" maxLength={256} value={prefix} readOnly={!canEdit} onChange={event => setPrefix(event.target.value)} />
      <label htmlFor="graph-suffix">뒤 문구</label><input id="graph-suffix" maxLength={256} value={suffix} readOnly={!canEdit} onChange={event => setSuffix(event.target.value)} />
      {canEdit && <button className="projects-primary" disabled={busy}>{busy ? '저장 중…' : '그래프 저장'}</button>}
    </form>}
    {message && <p role="status">{message}</p>}
    {canEdit && !!revision && <div className="projects-section">
      <h3>저장된 그래프 테스트</h3>
      <p>버전 {revision}을 실행해요. 저장하지 않은 수정은 반영되지 않습니다.</p>
      <form className="projects-form" onSubmit={startRun}>
        <label htmlFor="graph-run-input">테스트 입력</label>
        <input id="graph-run-input" maxLength={4096} value={input} onChange={event => setInput(event.target.value)} />
        <button disabled={runBusy || !!queuedId}>테스트 실행</button>
      </form>
      {runError && <p role="alert" className="projects-alert">{runError} {queuedId && <button onClick={() => { setRunError(''); setRetryPoll(n => n + 1) }}>상태 다시 확인</button>}</p>}
      {run && <div role="status">
        <p>버전 {run.revision} · {{ queued: '실행 대기 중', succeeded: '실행 완료', denied: '실행 권한 없음', invalid: '지원하지 않는 그래프' }[run.status]}</p>
        {run.status === 'succeeded' && <p style={{ whiteSpace: 'pre-wrap' }}>{run.output_text || '(빈 출력)'}</p>}
      </div>}
    </div>}
  </section>
}
