import { useEffect, useRef, useState } from 'react'
import { Activity, ArrowDownRight, ArrowRight, ChevronDown, Pause, Play, RefreshCw } from 'lucide-react'
import { useTranslation } from '../../../../locales'
import { dashboardApi, type CacheCall, type CacheFocus, type CacheGroup, type CacheMonitorReport } from '../../services/dashboardApi'
import './cacheMonitor.css'

const focuses: CacheFocus[] = ['all', 'first', 'recursive', 'after_tool', 'binding', 'drop', 'unknown']
const labels: Record<string, [string, string]> = {
  all: ['전체', 'All'], first: ['첫 호출', 'First call'], recursive: ['재귀', 'Recursion'], after_tool: ['도구 결과 직후', 'After tool'],
  binding: ['바인딩·정의 변경', 'Binding / tools'], drop: ['급락', 'Drops'], unknown: ['미확인', 'Unknown'],
  bind: ['자가 추가', 'Self-bind'], unbind: ['자가 제거', 'Self-unbind'], fold: ['접힌 도구 펼침', 'Fold activation'],
  same: ['동일', 'Unchanged'], add: ['추가', 'Added'], remove: ['제거', 'Removed'], replace: ['교체', 'Replaced'],
  schema: ['정의 변경', 'Definition'], order: ['순서 변경', 'Order'], tools: ['도구 목록', 'Tool list'],
  developer: ['시스템 지침', 'System'], system: ['시스템', 'System'], user: ['사용자 항목', 'User item'],
  assistant: ['이전 응답', 'Assistant'], controls: ['요청 설정', 'Settings'], instructions: ['지침', 'Instructions'],
  function_call: ['도구 호출', 'Tool call'], function_call_output: ['도구 결과', 'Tool result'], reasoning: ['추론 이력', 'Reasoning'],
  initial: ['첫 관측', 'First seen'], new_execution: ['새 실행', 'New execution'], new_user: ['새 입력', 'New user'],
  new_turn: ['새 턴', 'New turn'], internal: ['실행 내부', 'Internal'], retry: ['재시도', 'Retry'],
  compaction_change: ['압축 전환', 'Compaction'], boundary_removed: ['압축 경계 제거', 'Boundary removed'],
  no_baseline: ['비교 전 기록 없음', 'No baseline'], item_kind: ['항목 유형', 'Item type'], truncate: ['이력 축소', 'Shorter input'],
  append: ['뒤에 추가', 'Append'], runtime_tail: ['작업 현황 갱신', 'Runtime tail'], tail_change: ['마지막 항목 변경', 'Tail changed'],
  repeat: ['동일 요청', 'Repeat'], read_drop_unknown: ['급락 · 원인 미확인', 'Drop · unknown cause'],
  overlap: ['호출 겹침', 'Concurrent'], unobserved: ['전송 비교 불가', 'Wire unavailable'], incomplete: ['불완전', 'Incomplete'],
  completed: ['실행 완료', 'Completed'], running: ['실행 중', 'Running'], interrupted: ['중단', 'Interrupted'], failed: ['실패', 'Failed'],
  timeout: ['시간 초과', 'Timeout'], pending: ['대기', 'Pending'], partial: ['부분 응답', 'Partial'], policy: ['노출 정책', 'Policy'],
}

const num = (x?: number | null) => x == null ? '—' : x.toLocaleString(undefined, { maximumFractionDigits: 2 })
const pct = (x?: number | null) => x == null ? '—' : `${num(x)}%`
const short = (id: string) => id.slice(0, 8)
const time = (x?: number | null) => x == null ? '—' : new Date(x).toTimeString().slice(0, 8)
const stamp = (x?: number | null) => x == null ? '—' : new Date(x).toLocaleString([], { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false })
const age = (ms?: number) => ms == null ? '—' : ms < 60000 ? `${num(ms / 1000)}s` : `${num(ms / 60000)}m`

function useCopy() {
  const { locale } = useTranslation()
  const txt = (ko: string, en: string) => locale === 'ko' ? ko : en
  const name = (key?: string): string => {
    if (key?.startsWith('tools_')) return `${txt('도구', 'Tools')} · ${name(key.slice(6))}`
    return key ? labels[key]?.[locale === 'ko' ? 0 : 1] ?? key : '—'
  }
  return { txt, name }
}

function Bar({ value }: { value: number | null }) {
  return <span aria-hidden className="cm-bar" data-missing={value == null}><i style={{ width: `${Math.min(100, value ?? 0)}%` }} /></span>
}

function Pair({ row }: { row: CacheCall }) {
  const { txt, name } = useCopy()
  const ratio = row.terminal === 'completed' && row.reported_input && row.reported_read != null && row.reported_read <= row.reported_input
    ? row.reported_read / row.reported_input * 100 : null
  const diff = row.reported_read != null && row.previous_reported_read != null ? row.reported_read - row.previous_reported_read : null
  return <details className="cm-row" data-drop={Boolean(row.large_read_drop)}>
    <summary>
      <span><ChevronDown size={13} />{time(row.start_ms)}</span>
      <span>{short(row.execution_id)} · #{num(row.iteration)}</span>
      <span className="cm-reason">{row.large_read_drop && <ArrowDownRight size={14} />}{name(row.reason)}</span>
      <span data-label={txt('읽기 / 입력', 'Read / input')}>{num(row.reported_read)} / {num(row.reported_input)}</span>
      <span>{pct(ratio)}</span><span>{age(row.idle_ms)}</span>
    </summary>
    <div className="cm-detail">
      <div><b>{txt('호출', 'Call')}</b>{row.provider} · {row.model}<br />{name(row.transition)} · {row.terminal === 'completed' ? txt('응답 완료', 'Response complete') : name(row.terminal)}<br />{txt('시도', 'Attempt')} {num(row.attempt)} · {age(row.duration_ms)}</div>
      <div><b>{txt('읽기 변화', 'Read change')}</b>{num(row.previous_reported_read)} → {num(row.reported_read)} ({diff != null && diff > 0 ? '+' : ''}{num(diff)})<br />{txt('캐시 쓰기', 'Write')} {num(row.reported_write)} · {txt('출력', 'Output')} {num(row.reported_output)}</div>
      <div><b>{txt('일치한 앞부분 / 이전 항목 수', 'Equal prefix / prior items')}</b>{num(row.equal_input_items)} / {num(row.previous_input_items)} · {name(row.input_change ?? row.wire_change)}<br />{row.instructions_changed && name('instructions')} {row.controls_changed && name('controls')}</div>
      <div><b>{txt('도구 정의와 실행', 'Tools and calls')}</b>{num(row.before_count)} → {num(row.tool_count)} · {name(row.tool_delta)} · +{num(row.tool_added)} / −{num(row.tool_removed)}<br />{txt('새 결과', 'New results')} {num(row.new_tool_results)} · {txt('활성', 'Activated')} {num(row.activated)} {row.rebind && ` · ${name(row.rebind)}`}</div>
      <div><b>{txt('직전 변경 확정', 'Committed before call')}</b>{Object.entries(row.changes).map(([k, v]) => `${name(k)} ${v}`).join(' · ') || '—'}<br />{stamp(row.start_ms)} · {row.execution_id}</div>
    </div>
  </details>
}

function Comparison({ title, data }: { title: string; data: CacheGroup }) {
  const { txt } = useCopy()
  return <div className="cm-compare"><span>{title}</span><b>{pct(data.share)}</b><Bar value={data.share} />
    <small>{num(data.measured)} / {num(data.calls)} {txt('회 측정', 'measured')} · {txt('읽기 유지', 'Retained')} {pct(data.retained)} · {txt('급락', 'Drops')} {data.comparable ? `${num(data.drops)}/${num(data.comparable)}` : '—'}</small>
  </div>
}

function OtherEvidence({ data }: { data: CacheMonitorReport }) {
  const { name, txt } = useCopy()
  const bins = ['< 1m', '1–5m', '5–15m', '15–30m', '30–60m', '≥ 60m']
  const bind = data.binding
  return <div className="cm-grid">
    <section><h3>{txt('도구 변경 다음 호출', 'Calls after tool changes')}</h3>
      <p>{txt('변경·활성화', 'Changes')} {num(bind.committed)} · {txt('타 대상/미상', 'Other / unknown')} {num(bind.other)} · {txt('연결된 호출', 'Linked calls')} {num(bind.followed)} · {txt('후속 호출 미확인', 'Unlinked')} {num(bind.unlinked)}</p>
      {(['bind', 'unbind', 'fold'] as const).map(k => <Comparison key={k} title={name(k)} data={bind.by_action[k]} />)}
      <p>{txt('전송 정의 변경', 'Wire changed')} {num(bind.wire_changed)} · {txt('동일', 'Unchanged')} {num(bind.wire_same)} · {txt('비교 불가', 'Unknown')} {num(bind.followed - bind.wire_same - bind.wire_changed)}</p>
    </section>
    <section><h3>{txt('쉬었다가 다시 호출했을 때', 'Reuse after an idle gap')}</h3>
      <p>{txt('같은 앞부분을 유지한 비교만 집계합니다. 경과 시간은 만료 증거가 아닙니다.', 'Comparable stable prefixes only. A gap does not prove expiry.')}</p>
      {data.ages.map((g, i) => <div key={bins[i]} className="cm-bin"><span>{bins[i]}</span><Bar value={g.retained} /><strong>{pct(g.retained)}</strong><span>{g.comparable ? `${num(g.drops)} / ${num(g.comparable)}` : '—'}</span></div>)}
      <small>{txt('읽기 유지율 · 급락 / 비교 가능 호출', 'Read retention · drops / comparable calls')}</small>
    </section>
    <section><h3>{txt('구독 한도와 실행 결과', 'Subscription windows and outcomes')}</h3>
      <p>{txt('요청 시작 때의 계정 사용률입니다. 동시 작업과 외부 사용이 섞일 수 있어 특정 실행의 차감량으로 보지 않습니다. 저장은 채택을 뜻하지 않습니다.', 'At request opening, including possible concurrent or external use. Not a per-run charge or proof of acceptance.')}</p>
      {data.window_count > data.windows.length && <small>{txt('최근 기록', 'Most recent')} {data.windows.length} / {data.window_count}</small>}
      {data.windows.length === 0 && <strong>{txt('비교할 계정별 한도 기록 없음', 'No attributable quota samples')}</strong>}
      {data.windows.map((w, i) => <div key={`${w.end}-${i}`} className="cm-window">
        <b>{num(w.minutes / 60)}h · {w.slot === 'primary' ? txt('기본 한도', 'Primary') : txt('보조 한도', 'Secondary')} · {txt('표본', 'samples')} {num(w.points)}</b>
        <strong>{w.conflict ? txt('동시 표본 불일치 · 비교 불가', 'Conflicting snapshots') : `${pct(w.first)} → ${pct(w.last)} · ${w.delta == null ? '—' : `+${w.delta.toLocaleString(undefined, { maximumFractionDigits: 6 })}%p`}`}</strong>
        {w.corrected && <small>{txt('사용률 하락 후 표본만 비교', 'Only samples after a decline')}</small>}
        <small>{stamp(w.start)} → {stamp(w.end)} · {txt('초기화', 'Reset')} {stamp(w.reset ? w.reset * 1000 : null)}</small>
        {w.delta != null && <>
          <span>{txt('구간 내 완료', 'Completions')} {num(w.completed)} / {num(w.executions)} · {num(w.completed_per_point)} {txt('완료 / 1%p', 'completed / pp')}</span>
          <span>{txt(`답변 저장 ${num(w.saved_runs)}건 · 결과 파일 ${num(w.files)}개`, `${num(w.saved_runs)} runs with saved replies · ${num(w.files)} result files`)}</span>
          <small>{txt('1%p당 답변 저장', 'Saved replies per pp')} · {num(w.saved_per_point)}</small>
        </>}
      </div>)}
      <p>{Object.entries(data.outcomes).map(([key, value]) => `${name(key)} ${num(value)}`).join(' · ')}</p>
    </section>
    <section><h3>{txt('겹쳐 실행된 분기', 'Overlapping branches')} · {num(data.parallel_count)}{data.parallel_limited && '+'}</h3>
      <p>{txt('같은 계정과 모델에서 일치한 앞부분의 최소 항목 수입니다. 서버 경로와 분기 간 캐시 공유 여부는 알 수 없습니다.', 'Lower bound on matching items for the same account and model. Server routing and cross-branch hits remain unknown.')}</p>
      {!data.parallel_count && <strong>{txt('확인된 동시 호출 쌍 없음', 'No verified overlaps')}</strong>}
      {data.parallel_count > data.parallel.length && <small>{txt('최근 비교 쌍', 'Recent pairs')} {data.parallel.length}</small>}
      {data.parallel.map((pair, i) => <div className="cm-window" key={`${pair.at}-${i}`}>
        <b>{pair.kind === 'graph' ? txt('그래프', 'Graph') : txt('위임', 'Delegation')} · {time(pair.at)} · {short(pair.left)} #{pair.left_branch} / {short(pair.right)} #{pair.right_branch}</b>
        <span>{txt('공통 항목', 'Shared items')} {num(pair.shared_items)} · {txt('양쪽 읽기', 'Reads')} {num(pair.left_read)} / {num(pair.right_read)}</span>
        <small>{pair.same_request_key == null ? txt('요청 키 비교 불가', 'Request key unknown') : pair.same_request_key ? txt('요청 캐시 키 동일', 'Same request cache key') : txt('요청 캐시 키 다름', 'Different request cache keys')}</small>
      </div>)}
    </section>
  </div>
}

export default function CacheMonitor() {
  const { txt, name } = useCopy()
  const [hours, setHours] = useState(24)
  const [execution, setExecution] = useState('')
  const [page, setPage] = useState({ offset: 0, until: 0 })
  const { offset, until } = page
  const table = useRef<HTMLElement>(null)
  const [focus, setFocus] = useState<CacheFocus>('all')
  const [live, setLive] = useState(true)
  const [tick, setTick] = useState(0)
  const [failure, setFailure] = useState('')
  const [result, setResult] = useState<{ key: string; value: CacheMonitorReport } | null>(null)
  const lastLoaded = useRef('')
  const query = new URLSearchParams({ hours: String(hours), focus, offset: String(offset) })
  if (execution) query.set('execution_id', execution)
  if (until) query.set('until_ms', String(until))
  const key = query.toString()
  const data = result?.key === key ? result.value : null
  const failed = key === failure
  const jobs = result?.value.jobs ?? []
  const currentJob = data?.jobs.find(job => job.id === execution)
  const reload = () => { setPage({ offset: 0, until: 0 }); setTick(n => n + 1) }
  const select = (id: CacheFocus) => { setFocus(id); setPage({ offset: 0, until: 0 }) }
  useEffect(() => {
    const controller = new AbortController()
    let timer: number | undefined
    const load = async () => {
      try {
        const value = await dashboardApi.getCacheMonitor(new URLSearchParams(key), controller.signal)
        if (!controller.signal.aborted) {
          lastLoaded.current = `${key}:${tick}`
          setResult({ key, value })
          setFailure('')
        }
      } catch {
        if (!controller.signal.aborted) setFailure(key)
      } finally {
        if (!controller.signal.aborted && live && !offset) {
          const whenVisible = () => {
            if (document.hidden) timer = window.setTimeout(whenVisible, 30000)
            else void load()
          }
          timer = window.setTimeout(whenVisible, 30000)
        }
      }
    }
    if (!live && lastLoaded.current === `${key}:${tick}`) return
    void load()
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [key, tick, live, offset])
  useEffect(() => { if (table.current) table.current.scrollTop = 0 }, [key])
  const current = data?.focused
  return <div className="cm-root">
    <div className="cm-top">
      <h2><Activity size={17} />{txt('캐시 추적', 'Cache trace')}</h2>
      <div className="cm-controls">
        <select aria-label={txt('관측 기간', 'Time window')} value={hours} onChange={e => { setHours(Number(e.target.value)); select('all'); setExecution('') }}>
          {[1, 6, 24, 72, 168].map(h => <option value={h} key={h}>{h < 48 ? `${h}${txt('시간', 'h')}` : `${h / 24}${txt('일', 'd')}`}</option>)}
        </select>
        <button type="button" onClick={() => setLive(x => !x)} aria-pressed={live} disabled={offset > 0}>{live && !offset ? <Pause size={13} /> : <Play size={13} />} {live && !offset ? txt('30초 자동 갱신', 'Live · 30s') : txt('일시 정지', 'Paused')}</button>
        <button type="button" onClick={reload} aria-label={txt('캐시 다시 읽기', 'Reload cache data')}><RefreshCw size={14} /></button>
      </div>
    </div>
    <div className="cm-top">
      <select aria-label={txt('실행 선택', 'Execution')} value={execution} onChange={e => { setExecution(e.target.value); select('all') }}>
        <option value="">{txt('모든 실행', 'All executions')}{data && ` · ${jobs.length}`}</option>
        {execution && !jobs.some(j => j.id === execution) && <option value={execution}>{short(execution)} · {txt('표본 없음', 'No samples')}</option>}
        {jobs.map(j => <option key={j.id} value={j.id}>{stamp(j.started)} · {short(j.id)} · {j.model} · {name(j.status)} · {num(j.calls)}</option>)}
      </select>
      {focus !== 'all' && !data && <button type="button" onClick={() => select('all')}>{txt('필터 해제', 'Clear filter')}</button>}
    </div>
    {failed && <p role="alert">{txt('새 기록을 읽지 못했습니다. 표시된 시각을 확인해 주세요.', 'Refresh failed. Check the timestamp on the last result.')}</p>}
    {!failed && !data && <p role="status">{txt('호출 기록을 읽고 있습니다…', 'Reading calls…')}</p>}
    {data && current && <>
      <div className="cm-source"><span>{txt('기준', 'As of')} {stamp(data.as_of)} · {txt('상세 기록 시작', 'First sample')} {stamp(data.coverage.from_ms)}</span>
        <span>{data.coverage.source === 'legacy' ? txt('이전 기록 · 제한된 표본', 'Legacy records · sample') : data.coverage.source === 'absent' ? txt('상세 기록 없음', 'No trace') : data.coverage.partial ? txt('일부 기록만 확인', 'Partial coverage') : txt('보존된 호출 기준', 'Retained records')}</span>
      </div>
      <div className="cm-summary" role="group" aria-label={txt('캐시 비중 요약', 'Cache share summary')}>
        <div><span>{txt('전체 원장 · 캐시 비중', 'Ledger · cached share')}</span><strong>{pct(data.ledger.share)}</strong><Bar value={data.ledger.share} /><small>{data.ledger.share == null ? txt('비중 미확인', 'No data') : `${num(data.ledger.cached)} / ${num(data.ledger.input)}`}</small></div>
        {(['first', 'recursive', 'after_tool'] as const).map(k => <button key={k} type="button" onClick={() => select(k)}><span>{name(k)}<ArrowRight size={13} /></span><strong>{pct(data.groups[k].share)}</strong><Bar value={data.groups[k].share} /><small>{num(data.groups[k].measured)} / {num(data.groups[k].calls)} {txt('회 측정', 'measured')}</small></button>)}
      </div>
      <details className="cm-ledger"><summary>{txt('원장 모델별 내역', 'Ledger by model')} · {num(data.ledger.entries)} {txt('건', 'entries')} · {txt('분모 미확인', 'Unresolved')} {num(data.ledger.unresolved)}{data.ledger.model_count > data.ledger.models.length && ` · ${data.ledger.models.length}/${data.ledger.model_count}`}</summary>
        <p>{txt('원장은 선택 기간 전체의 저장값이며 미보고가 0으로 남은 과거 기록도 포함할 수 있습니다. 아래 상세 관측과 합산하지 않습니다.', 'Stored totals can include historical compatibility zeros. Never add these totals to the call sample.')}</p>
        {data.ledger.models.map((m, i) => <div className="cm-line" key={i}><span>{m.model}</span><span>{num(m.cached)} / {num(m.input)}</span><b>{pct(m.share)}</b></div>)}
      </details>
      <div className="cm-source"><span>{txt('전송 관측', 'Wire')} {num(data.observed.wire)} · {txt('사용량만', 'Handler only')} {num(data.observed.handler)} · {txt('읽기 비교 가능', 'Comparable reads')} {num(data.observed.baseline)} · {txt('새 입력 전환', 'New user')} {num(data.observed.new_user)}</span></div>
      <p>{txt('전송 비교는 지원되는 Codex WebSocket 요청만 가능합니다. 첫 호출은 반복 번호 0의 첫 시도이며, 새 입력 전환과 다릅니다.', 'Wire comparison is limited to eligible Codex WebSocket requests. Step 0, attempt 1 does not necessarily mean a new user message.')}</p>
      {currentJob && <p>{name(currentJob.status)} · {stamp(currentJob.started)} → {stamp(currentJob.finished)} · {txt('저장된 최종 답변', 'Saved final messages')} {currentJob.saved_messages} · {txt('결과 파일', 'Result files')} {currentJob.files}</p>}
      <h3>{txt('호출별 비교', 'Compare calls')} · {name(focus)}</h3>
      <div className="cm-reading"><b>{pct(current.share)}</b> {current.measured ? `${num(current.cached)} / ${num(current.input)}` : '—'} {txt('토큰', 'tokens')} · {txt('신규', 'Uncached')} {num(current.measured ? current.fresh : null)} · {txt('측정', 'Measured')} {num(current.measured)}/{num(current.calls)} · {txt('읽기 유지', 'Read retention')} {pct(current.retained)} · {txt('읽기 미확인 입력', 'Inputs without a valid read')} {num(current.unpaired_input)}</div>
      <div className="cm-controls cm-filters">{focuses.map(k => <button type="button" key={k} aria-pressed={focus === k} onClick={() => select(k)}>{name(k)} <b>{num(data.groups[k].calls)}</b></button>)}</div>
      {Object.keys(data.reasons).length > 0 && <p className="cm-warn">{txt('급락과 함께 관측된 변화', 'Changes coinciding with drops')}: {Object.entries(data.reasons).map(([k, n]) => `${name(k)} ${n}`).join(' · ')}</p>}
      <section className="cm-table" ref={table}>
        <div className="cm-head"><span>{txt('시각', 'Time')}</span><span>{txt('실행 · 반복', 'Run · step')}</span><span>{txt('관측한 변화', 'Observed change')}</span><span>{txt('읽기 / 입력', 'Read / input')}</span><span>{txt('비중', 'Share')}</span><span>{txt('유휴', 'Idle')}</span></div>
        {!data.timeline.length && <p>{txt('이 조건에서 확인된 호출이 없습니다.', 'No matching calls.')}</p>}
        {data.timeline.map(r => <Pair key={`${r.execution_id}:${r.start_ms}:${r.iteration}:${r.attempt}:${r.transport_attempt}`} row={r} />)}
      </section>
      <div className="cm-page"><small>{data.timeline.length ? `${offset + 1}–${offset + data.timeline.length} / ${num(data.matched)}` : '—'}</small>
        <button type="button" disabled={!offset} onClick={() => setPage({ offset: Math.max(0, offset - data.page_size), until: offset > data.page_size ? until : 0 })}>{txt('이전', 'Previous')}</button>
        <button type="button" disabled={offset + data.page_size >= data.matched} onClick={() => setPage({ offset: offset + data.page_size, until: data.as_of })}>{txt('다음', 'Next')}</button>
      </div>
      <div className="cm-grid">
        <section><h3>{txt('단계별 캐시 비중과 유지율', 'Share and retention by stage')}</h3>
          {(['first', 'recursive', 'after_tool'] as const).map(k => <Comparison key={k} title={name(k)} data={data.groups[k]} />)}
        </section>
        <section><h3>{txt('비교 기준', 'Comparison rules')}</h3>
          <p>{txt('유지율은 직전 읽기와 현재 읽기 중 작은 값의 합을 직전 읽기 합으로 나눕니다. 같은 토큰이라는 뜻은 아닙니다.', 'Retention sums the smaller read in each pair over the sum of prior reads. Token identity is unknown.')}</p>
          <p>{txt('바인딩은 같은 실행·프로세서에서 변경이 확정된 다음 호출에 연결합니다. 실제 도구 정의가 달라졌는지는 별도로 비교합니다.', 'Committed changes are linked to a subsequent call by execution and processor. The wire definition is checked separately.')}</p>
          <p>{txt('원장·구독·병렬 분기는 전체 실행 기준이며, 나머지 분석은 선택한 실행 기준입니다.', 'Ledger, subscription and overlaps span all runs. The rest follows the selected run.')}</p>
        </section>
      </div>
      <OtherEvidence data={data} />
      <p>{txt('비중 = 보고된 읽기 합계 ÷ 해당 입력 합계. 급락은 입력이 90% 이상 유지됐는데 읽기가 절반 이하로 4,096토큰 이상 줄어든 경우입니다. — 는 미관측입니다.', 'Share = reported reads / paired inputs. A drop requires ≥90% input retained and a decline of ≥4,096 to at most half the previous read. — means unavailable.')}</p>
    </>}
  </div>
}
