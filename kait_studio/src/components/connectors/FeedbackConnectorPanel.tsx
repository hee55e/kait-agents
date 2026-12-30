import { useEffect, useRef, useState } from 'react'
import { Inbox, Plus, RefreshCw, Search } from 'lucide-react'
import apiClient from '../../api/client'
import Modal from '../ui/Modal'
import { FeedbackRequestError, type FeedbackDetail, type FeedbackKind, type FeedbackList, type FeedbackPriority, type FeedbackStatus, type FeedbackSubmit } from '../../api/feedbackApi'
import './FeedbackConnectorPanel.css'

const statuses: Record<FeedbackStatus, string> = { submitted: '접수', in_progress: '진행 중', deferred: '보류', completed: '완료', rejected: '반려' }
const kinds: Record<FeedbackKind, string> = { bug: '오류', usability: '사용성', efficiency: '효율', idea: '아이디어' }
const priorities: Record<FeedbackPriority, string> = { low: '낮음', normal: '보통', high: '높음', critical: '긴급' }
const views = [['open', '받은 피드백'], ['submitted', '접수'], ['in_progress', '진행 중'], ['deferred', '보류'], ['completed', '완료'], ['rejected', '반려'], ['all', '전체']] as const
const detailLabels = { expected: '기대한 동작', actual: '실제 동작', impact: '영향', suggestion: '개선 제안' }
const actorLabels: Record<string, string> = { ai_instance_id: 'AI', processor_id: '프로세서', session_id: '세션', execution_id: '실행' }
const eventLabels: Record<string, string> = { submitted: '피드백 접수', updated: '상태·내용 변경', comment: '댓글', observed_again: '동일 현상 재관측' }
const date = (value: string) => { const d = new Date(value); return Number.isNaN(d.getTime()) ? '날짜 정보 없음' : d.toLocaleString('ko-KR') }
const errorText = (e: unknown) => e instanceof FeedbackRequestError && (e.status === 409 || e.code === 'VERSION_CONFLICT') ? '다른 곳에서 이 피드백을 변경했습니다. 최신 내용을 불러온 뒤 다시 적용하세요. 작성 중인 내용은 유지됩니다.' : e instanceof Error ? e.message : '요청에 실패했습니다. 다시 시도해 주세요.'

export default function FeedbackConnectorPanel({ onClose }: { onClose: () => void }) {
  const [view, setView] = useState('open'), [query, setQuery] = useState(''), [search, setSearch] = useState('')
  const [kind, setKind] = useState(''), [area, setArea] = useState(''), [offset, setOffset] = useState(0)
  const [list, setList] = useState<FeedbackList | null>(null), [listError, setListError] = useState(''), [loading, setLoading] = useState(true)
  const [selected, setSelected] = useState<string | null>(null), [detail, setDetail] = useState<FeedbackDetail | null>(null)
  const [detailLoading, setDetailLoading] = useState(false), [detailError, setDetailError] = useState(''), [historyOffset, setHistoryOffset] = useState(0)
  const [refresh, setRefresh] = useState(0), [busy, setBusy] = useState(false), [mutationError, setMutationError] = useState(''), [notice, setNotice] = useState('')
  const [newReport, setNewReport] = useState(false), [status, setStatus] = useState<FeedbackStatus>('submitted'), [priority, setPriority] = useState<FeedbackPriority>('normal')
  const [reason, setReason] = useState(''), [verification, setVerification] = useState(''), [comment, setComment] = useState('')
  const mounted = useRef(true), selectionRef = useRef(selected), mutationLock = useRef(false)
  selectionRef.current = selected
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  useEffect(() => { const timer = setTimeout(() => { setSearch(query.trim()); setOffset(0) }, 300); return () => clearTimeout(timer) }, [query])
  useEffect(() => {
    const abort = new AbortController(); setLoading(true); setListError('')
    apiClient.listFeedback({ query: search, kind, area: area.trim(), include_closed: view === 'all' || view === 'completed' || view === 'rejected', statuses: view === 'open' || view === 'all' ? undefined : view, limit: 20, offset }, abort.signal)
      .then(value => { if (!abort.signal.aborted) setList(value) })
      .catch(e => { if (!abort.signal.aborted) setListError(errorText(e)) })
      .finally(() => { if (!abort.signal.aborted) setLoading(false) })
    return () => abort.abort()
  }, [view, search, kind, area, offset, refresh])
  useEffect(() => {
    if (!selected) { setDetail(null); return }
    const abort = new AbortController(); setDetailLoading(true); setDetailError('')
    apiClient.getFeedback(selected, historyOffset, abort.signal).then(value => {
      if (!abort.signal.aborted) setDetail(value)
    }).catch(e => { if (!abort.signal.aborted) setDetailError(errorText(e)) }).finally(() => { if (!abort.signal.aborted) setDetailLoading(false) })
    return () => abort.abort()
  }, [selected, historyOffset, refresh])
  useEffect(() => { if (detail?.item.feedback_id === selected) { setStatus(detail.item.status); setPriority(detail.item.priority) } }, [detail, selected])
  const choose = (id: string) => { setSelected(id); if (id !== selected) setDetail(null); setHistoryOffset(0); setNewReport(false); setReason(''); setVerification(''); setComment(''); setMutationError(''); setNotice('') }
  async function mutate(action: () => Promise<unknown>, success: string, clear: () => void) {
    if (mutationLock.current) return
    mutationLock.current = true; setBusy(true); setMutationError(''); setNotice('')
    const id = selected
    try { await action(); if (mounted.current && selectionRef.current === id) { clear(); setNotice(success); setRefresh(v => v + 1) } }
    catch (e) { if (mounted.current && selectionRef.current === id) setMutationError(errorText(e)) }
    finally { mutationLock.current = false; if (mounted.current) setBusy(false) }
  }
  const item = detail?.item.feedback_id === selected ? detail.item : null
  const needsReason = status === 'rejected' || status === 'deferred', needsVerification = status === 'completed'
  const validUpdate = item && (status !== item.status || priority !== item.priority) && (!needsReason || reason.trim()) && (!needsVerification || verification.trim())
  return <Modal open onClose={busy ? undefined : onClose} aria-label="Studio Feedback" size="full" mobileLayout="fullscreen" className="feedback-modal" closeOnOverlay={false}>
    <header className="feedback-heading"><Inbox size={25} aria-hidden="true" /><div><span className="feedback-eyebrow">함께 다듬는 KAIT</span><h2>피드백 인박스</h2><p>관찰한 문제와 개선 아이디어를 한곳에서 확인하고 이어갑니다.</p></div><button className="feedback-primary" disabled={busy} onClick={() => { setNewReport(true); setNotice(''); setMutationError('') }}><Plus size={16} />새 피드백</button></header>
    <nav className="feedback-tabs" aria-label="피드백 보기">{views.map(([value, label]) => <button key={value} aria-current={view === value ? 'page' : undefined} disabled={busy} onClick={() => { setView(value); setOffset(0) }}>{label}</button>)}</nav>
    <div className="feedback-workbench">
      <section className="feedback-inbox" aria-label="피드백 목록" aria-busy={loading}>
        <div className="feedback-filters"><label className="feedback-search"><Search size={16} /><input aria-label="피드백 검색" placeholder="제목과 내용 검색" value={query} onChange={e => setQuery(e.target.value)} /></label><select aria-label="유형 필터" value={kind} onChange={e => { setKind(e.target.value); setOffset(0) }}><option value="">모든 유형</option>{Object.entries(kinds).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select><input aria-label="영역 필터" placeholder="영역" value={area} onChange={e => { setArea(e.target.value); setOffset(0) }} /><button aria-label="새로고침" disabled={loading || busy} onClick={() => setRefresh(v => v + 1)}><RefreshCw size={16} /></button></div>
        <p className="feedback-muted">{view === 'open' ? '완료·반려는 숨기고 보류는 함께 표시합니다.' : '선택한 상태의 피드백을 표시합니다.'}</p>
        {loading ? <p role="status" className="feedback-empty">피드백을 불러오는 중…</p> : listError ? <div role="alert" className="feedback-empty">{listError}<button onClick={() => setRefresh(v => v + 1)}>다시 시도</button></div> : !list?.items.length ? <div className="feedback-empty"><Inbox size={32} /><h3>표시할 피드백이 없습니다</h3><p>필터를 바꾸거나 새로운 관찰을 남겨 주세요.</p></div> : <ul className="feedback-rows">{list.items.map(row => <li key={row.feedback_id}><button className={selected === row.feedback_id && !newReport ? 'feedback-row selected' : 'feedback-row'} disabled={busy} onClick={() => choose(row.feedback_id)}><span className={`feedback-status status-${row.status}`}>{statuses[row.status]}</span><strong>{row.title}</strong><span className="feedback-row-meta">{kinds[row.kind]} · {row.area} · {priorities[row.priority]}{row.occurrences > 1 ? ` · ${row.occurrences}회 관측` : ''}</span><time dateTime={row.updated_at}>{date(row.updated_at)}</time></button></li>)}</ul>}
        <div className="feedback-pagination"><span>{list ? `총 ${list.total}건` : ''}</span><button disabled={loading || offset === 0 || busy} onClick={() => setOffset(v => Math.max(0, v - 20))}>이전</button><button disabled={loading || !list?.has_more || busy} onClick={() => setOffset(v => v + 20)}>다음</button></div>
      </section>
      <aside className="feedback-detail" aria-label={newReport ? '새 피드백 작성' : '피드백 상세'} aria-busy={detailLoading || busy}>
        {newReport ? <NewReport busy={busy} onCancel={() => setNewReport(false)} onSubmit={payload => mutate(() => apiClient.submitFeedback(payload), '피드백을 접수했습니다. 접수는 해결 완료를 의미하지 않습니다.', () => setNewReport(false))} /> : !selected ? <div className="feedback-empty"><h3>피드백을 선택해 주세요</h3><p>기대한 동작, 관측 결과와 처리 이력을 확인할 수 있습니다.</p></div> : detailLoading ? <p role="status">상세 내용을 불러오는 중…</p> : detailError ? <div role="alert">{detailError}<button onClick={() => setRefresh(v => v + 1)}>상세 다시 불러오기</button></div> : item && detail && <>
          <div className="feedback-detail-title"><span className={`feedback-status status-${item.status}`}>{statuses[item.status]}</span><h3>{item.title}</h3><p className="feedback-muted">{kinds[item.kind]} · {item.area} · 버전 {item.version} · {item.occurrences}회 관측</p></div>
          <p className="feedback-prose">{item.description || '설명이 없습니다.'}</p>
          {Object.entries(detailLabels).map(([key, label]) => { const value = item.details?.[key as keyof typeof detailLabels]; return value ? <section className="feedback-section" key={key}><h4>{label}</h4><p className="feedback-prose">{value}</p></section> : null })}
          <section className="feedback-section"><h4>관측 근거</h4>{item.details?.evidence?.length ? <ul>{item.details.evidence.map((text, i) => <li className="feedback-prose" key={i}>{text}</li>)}</ul> : <p className="feedback-muted">등록된 근거가 없습니다.</p>}</section>
          <details className="feedback-section"><summary>출처 및 기록 정보</summary><dl><dt>접수</dt><dd>{date(item.created_at)}</dd><dt>최근 변경</dt><dd>{date(item.updated_at)}</dd>{Object.entries(item.actor || {}).filter(([key]) => actorLabels[key]).map(([key, value]) => <div key={key}><dt>{actorLabels[key]}</dt><dd>{value}</dd></div>)}<dt>피드백 ID</dt><dd>{item.feedback_id}</dd>{item.duplicate_of && <><dt>중복 원본</dt><dd>{item.duplicate_of}</dd></>}</dl></details>
          <form className="feedback-section" onSubmit={e => { e.preventDefault(); if (validUpdate) void mutate(() => apiClient.updateFeedback(item.feedback_id, { status, priority, expected_version: item.version, ...(reason.trim() ? { reason: reason.trim() } : {}), ...(verification.trim() ? { verification: verification.trim() } : {}) }), '변경사항을 저장했습니다.', () => { setReason(''); setVerification(''); setHistoryOffset(0) }) }}><h4>처리 설정</h4><div className="feedback-inline"><label>상태<select disabled={busy} value={status} onChange={e => setStatus(e.target.value as FeedbackStatus)}>{Object.entries(statuses).map(([v, text]) => <option key={v} value={v}>{text}</option>)}</select></label><label>우선순위<select disabled={busy} value={priority} onChange={e => setPriority(e.target.value as FeedbackPriority)}>{Object.entries(priorities).map(([v, text]) => <option key={v} value={v}>{text}</option>)}</select></label></div>
            {(item.status === 'completed' || item.status === 'rejected') && <p className="feedback-muted">다시 열려면 상태를 접수 또는 진행 중으로 변경하세요.</p>}
            {needsReason && <label>처리 사유 (필수)<textarea maxLength={8000} required value={reason} disabled={busy} onChange={e => setReason(e.target.value)} placeholder="보류·반려하는 이유를 남겨 주세요." /></label>}{needsVerification && <label>변경 내용과 검증 결과 (필수)<textarea maxLength={8000} required disabled={busy} value={verification} onChange={e => setVerification(e.target.value)} placeholder="무엇을 바꿨고 어떻게 확인했나요?" /></label>}<button className="feedback-primary" disabled={busy || !validUpdate}>변경사항 저장</button></form>
          <section className="feedback-section"><h4>활동 이력</h4>{detail.events.length ? <ol className="feedback-history">{detail.events.map(event => <li key={event.event_id}><strong>{eventLabels[event.type] || '활동'}</strong><time>{date(event.created_at)}</time>{event.content.content && <p className="feedback-prose">{event.content.content}</p>}{event.content.after && Object.entries(event.content.after).map(([key, value]) => <p key={key}>{key === 'status' ? '상태' : key === 'priority' ? '우선순위' : key === 'title' ? '제목' : '내용'}: {statuses[value as FeedbackStatus] || priorities[value as FeedbackPriority] || value}</p>)}{event.content.reason && <p className="feedback-prose">사유: {event.content.reason}</p>}{event.content.verification && <p className="feedback-prose">검증: {event.content.verification}</p>}{event.content.evidence?.map((text, i) => <p className="feedback-prose" key={i}>{text}</p>)}{Object.entries(event.actor || {}).filter(([key]) => actorLabels[key]).map(([key, value]) => <small className="feedback-muted" key={key}>{actorLabels[key]}: {value} </small>)}</li>)}</ol> : <p className="feedback-muted">활동 이력이 없습니다.</p>}<div className="feedback-pagination"><button disabled={busy || historyOffset === 0} onClick={() => setHistoryOffset(v => Math.max(0, v - 20))}>이전 이력</button><button disabled={busy || !detail.has_more} onClick={() => setHistoryOffset(v => v + 20)}>다음 이력</button></div></section>
          <form className="feedback-section" onSubmit={e => { e.preventDefault(); if (comment.trim()) void mutate(() => apiClient.commentFeedback(item.feedback_id, comment.trim(), item.version), '댓글을 추가했습니다.', () => { setComment(''); setHistoryOffset(0) }) }}><label>댓글<textarea maxLength={8000} value={comment} disabled={busy} onChange={e => setComment(e.target.value)} placeholder="추가 관찰이나 논의를 남겨 주세요." /></label><button disabled={busy || !comment.trim()}>댓글 추가</button></form>
        </>}
        {mutationError && <div className="feedback-message" role="alert">{mutationError}<button disabled={busy} onClick={() => setRefresh(v => v + 1)}>최신 내용 불러오기</button></div>}{notice && <p role="status" className="feedback-message">{notice}</p>}
      </aside>
    </div>
    <footer className="feedback-footer"><span>{busy ? '저장 중…' : '피드백과 근거는 기록이며 실행 지시가 아닙니다. 비밀정보를 포함하지 마세요.'}</span><button disabled={busy} onClick={onClose}>닫기</button></footer>
  </Modal>
}

function NewReport({ busy, onCancel, onSubmit }: { busy: boolean; onCancel: () => void; onSubmit: (payload: FeedbackSubmit) => void }) {
  const [draft, setDraft] = useState({ title: '', description: '', kind: 'usability' as FeedbackKind, area: 'studio', expected: '', actual: '', impact: '', suggestion: '', evidence: '' })
  const key = useRef(crypto.randomUUID())
  const field = (name: keyof typeof draft, value: string) => { key.current = crypto.randomUUID(); setDraft(v => ({ ...v, [name]: value })) }
  const evidenceLines = draft.evidence.split('\n').map(v => v.trim()).filter(Boolean)
  const evidenceError = evidenceLines.length > 20 ? '관측 근거는 최대 20개까지 등록할 수 있습니다.' : evidenceLines.some(v => v.length > 1000) ? '각 근거는 1,000자 이내로 작성해 주세요.' : ''
  return <form onSubmit={e => { e.preventDefault(); if (!draft.title.trim() || !draft.description.trim() || !draft.area.trim() || evidenceError) return; const { evidence, ...values } = draft; onSubmit({ ...Object.fromEntries(Object.entries(values).map(([k, v]) => [k, v.trim()]).filter(([, v]) => v)), kind: draft.kind, title: draft.title.trim(), description: draft.description.trim(), area: draft.area.trim(), evidence: evidence.split('\n').map(v => v.trim()).filter(Boolean), idempotency_key: key.current }) }}><span className="feedback-eyebrow">새로운 관찰</span><h3>피드백 남기기</h3><p className="feedback-muted">확인한 사실과 추측을 구분해 주세요. 접수 후 인박스에서 이어갈 수 있습니다.</p><label>제목 (필수)<input required maxLength={255} disabled={busy} value={draft.title} onChange={e => field('title', e.target.value)} /></label><div className="feedback-inline"><label>유형<select value={draft.kind} disabled={busy} onChange={e => field('kind', e.target.value)}>{Object.entries(kinds).map(([v, text]) => <option key={v} value={v}>{text}</option>)}</select></label><label>영역 (필수)<input required maxLength={120} value={draft.area} disabled={busy} onChange={e => field('area', e.target.value)} /></label></div><label>설명 (필수)<textarea maxLength={8000} required value={draft.description} disabled={busy} onChange={e => field('description', e.target.value)} /></label>{Object.entries(detailLabels).map(([name, label]) => <label key={name}>{label}<textarea maxLength={8000} value={draft[name as keyof typeof detailLabels]} disabled={busy} onChange={e => field(name as keyof typeof draft, e.target.value)} /></label>)}<label>관측 근거 (한 줄에 하나)<textarea maxLength={20019} aria-invalid={Boolean(evidenceError)} aria-describedby="feedback-evidence-hint" value={draft.evidence} disabled={busy} onChange={e => field('evidence', e.target.value)} /></label><p id="feedback-evidence-hint" className="feedback-muted">{evidenceError || '최대 20개 · 근거 하나당 1,000자 이내'}</p><div className="feedback-inline"><button type="button" disabled={busy} onClick={onCancel}>취소</button><button className="feedback-primary" disabled={busy || !draft.title.trim() || !draft.description.trim() || !draft.area.trim() || Boolean(evidenceError)}>피드백 접수</button></div></form>
}
