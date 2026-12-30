# 범용 Park/Resume 프리미티브 설계

2026-12-04. Owner 지시: `browser_auth_wait`를 범용 park/resume로 일반화 — "2차 인증 기다리기"와 "오너 수 기다리기"가 같은 프리미티브가 되게.

## 0. 결론

**새 프리미티브를 만들지 않는다.** park/resume은 이미 3개 있고, 그중 `browser_auth_wait`만 공용 척추를 안 쓴다. 할 일은 "네 번째 경로 추가"가 아니라 **`browser_auth_wait`를 공용 척추로 이관하고, 인증 전용 부분을 `ParkKind` 전략으로 뽑아내는 것**이다.

그리고 오너 수 기다리기에는 **서버측 park watcher**가 필요하다. 이게 없으면 park는 "아무도 못 깨우는 좀비"가 된다(2026-08-02 HITL pending 8.8일 잔존 사고와 같은 실패).

## 1. 실측한 현재 상태

### 1.1 병렬 구현 3개

| 경로 | 파일 | 공용 전이 계약 사용 | 세대 |
|---|---|---|---|
| Graph HITL | `services/execution/graph_hitl_transition_barrier.py` | `commit_transition` (:451), `validate_transition_receipt` (:483,:501,:827) | 신 |
| Recursion HITL (승인/질문) | `services/execution/recursion_hitl_resume_admission.py` | `commit_transition` (:1311), `DurableTransitionSpec` (:1135) | 신 |
| Browser auth (OTP) | `services/execution/browser_auth_wait.py` | **없음** — `append_execution_event` 손수 호출 | 구 |

`rg commit_transition browser_auth_wait.py` → 0건. 이게 일반화의 실체다.

### 1.2 이미 공유하고 있는 척추 (재사용 대상, 새로 만들 것 아님)

- `ExecutionRecoveryDisposition.RECURSION_HITL_PARKED` — `db_models/execution_state.py:242`
- `release_session_runnable_slot` — `services/execution/session_runnable_slot.py:897`
- `admit_session_continuation` / `lock_session_continuation_scope` / `mark_session_continuation_candidate` / `publish_session_continuation_exact_claim` — `services/execution/session_continuation_admission.py`
- `DurableTransitionSpec` / `DurableTransitionReceipt` / `commit_transition` / `validate_transition_receipt` — `core/execution/durable_transition_contract.py:57,77`, `services/execution/durable_transition_barrier.py:897,1110`
- `lock_execution_state_for_owned_lease`, `get_bound_execution_process_identity` — lease 소유권
- `tool_occurrence_settlement` (`TOOL_TERMINAL_EVENT_TYPES`, `tool_barrier_identity`) — 정확한 툴 절단점 판정
- 재시작 복구가 `RECURSION_HITL_PARKED`를 이미 인지 — `startup_recovery.py:792,870,875,880,1110,1321,1472`, `restart_recovery_classification.py:451`, `execution_recovery.py:1004`

### 1.3 `browser_auth_wait`에서 인증 전용인 부분 (= 파라미터화 대상)

| 요소 | 위치 | 성격 |
|---|---|---|
| `BROWSER_AUTH_TOOL_ACTION = "request_otp"` | `core/execution/browser_auth_wait.py:12` | 인증 전용 |
| `matches_browser_auth_tool_args` — 키 집합을 `{action,session_id,target_id,target_generation}`으로 고정, `action=="request_otp"` 강제 | `:174` | 인증 전용 |
| `require_browser_auth_transcript` — tail tool name `"browser"` 강제 | `:186` | 인증 전용 |
| `BrowserAuthPrompt` — `_HTTPS_ORIGIN`, kind ∈ {otp,login,official_login,managed_login} | `:63` | 인증 전용 |
| `BrowserAuthWait` 필드 — `browser_runtime_id/session_id/target_id/generation` | `:23` | 인증 전용 |
| `commit_browser_auth_prompt` — `EventType.HITL_REQUEST` + `browser_auth` 메타 발행 | `:402` | 인증 전용 |
| `load_browser_auth_prompt_residue` | `:440` | 인증 전용 |
| `_settle_browser_auth_wait` — 툴 결과 `"browser_auth_verified"` 재구성 | `hitl_iteration_adapter.py:377` | 인증 전용 |
| `BROWSER_AUTH_RESUME_KEY` locator | `:13` | 인증 전용 |
| evidence `outcome: "verified_success"` 고정 | `:194` | 인증 전용(값만) |

### 1.4 이미 범용인 부분 (그대로 승격)

`park_browser_auth_wait`(:102)의 몸통은 사실상 전부 범용이다:
checkpoint(pre_wait_transcript) → wait admission → slot release → `INTERRUPTED` + `RECURSION_HITL_PARKED` + reason.
`coordinate_verified_browser_auth`(:247)도 범용: evidence → successor 생성 → link → `admit_session_continuation` → publish claim.
`load_browser_auth_resume`(:334), `consume_browser_auth_receipt`(:475)도 범용.

## 2. 목표 계약

### 2.1 3층 구조

```
[AI 표면]  park 도구  ──────────────┐
                                     │  (선언: 무엇을, 누가 깨울지, 언제까지)
[의미 소유]  park core  ◄────────────┘
             ├─ ParkKind 전략 (판정/프롬프트/정산만 위임)
             ├─ 공용 척추 (durable_transition_barrier + session_continuation_admission)
             └─ park evidence ingress  ◄── 증거 생산자 3종
                                            ├─ browser_verifier (OTP)
                                            ├─ park_watcher (서버측 조건 감시)
                                            └─ external (webhook / event_bus)
```

### 2.2 `ParkKind` 전략 (플러그인 지점)

```python
class ParkKind(Protocol):
    kind: str                          # "browser_auth" | "owner_input" | ...
    def matches_occurrence(self, args: Mapping) -> bool: ...
    def build_prompt(self, wait: ParkWait) -> dict: ...       # 오너 표면 메타
    def settle_result(self, wait: ParkWait, verdict: str) -> dict: ...  # 툴 결과 이벤트
    def allowed_producers(self) -> frozenset[str]: ...
```

핵심: **kind별로 갈리는 것은 이 5개뿐**이다. 저널 이벤트 이름·idempotency 키·상태 전이·slot release·successor admission·consume-once는 전부 core 소유.

`browser_auth`는 이 인터페이스의 **첫 구현체**가 된다. 기존 `matches_browser_auth_tool_args`는 `BrowserAuthKind.matches_occurrence`로 이동하되 **판정 로직은 한 글자도 바꾸지 않는다**(회귀 방지).

### 2.3 `park_wait` — 범용 대기 레코드

```python
@dataclass(frozen=True, slots=True)
class ParkWait:
    source_execution_id: UUID
    wait_id: UUID
    kind: str
    tool_call_id: str
    recursion_id: str
    iteration: int
    subject: Mapping[str, str]     # kind별 불투명 바인딩 (browser면 runtime/session/target/generation)
    producers: tuple[str, ...]     # 이 park를 깨울 수 있는 생산자 (최소 1개 필수)
    deadline_at: datetime          # 필수. 무기한 park 금지
```

`subject`가 `BrowserAuthWait`의 6개 필드를 대체한다. 그래서 `_wait_from_row`(:148)와 `journal_binding`(:31)이 kind-중립이 된다.

### 2.4 park evidence ingress — 단일 의미 입구

```python
async def commit_park_evidence(
    wait: ParkWait,
    *,
    verdict: str,                 # "verified_success" | "condition_met" | "timed_out" | "cancelled"
    producer: str,                # allowed_producers 검증
    evidence: Mapping,            # 생산자별 증거 (opaque, digest로 봉인)
    turn_id: str,
) -> UUID:                        # successor_execution_id
```

이 함수가 `coordinate_verified_browser_auth`(:247)의 일반화다. 내부 순서(evidence → successor → link → admit → publish)는 그대로 유지한다.

**중요:** `verdict="timed_out"`도 정당한 증거다. successor가 "아직 안 옴" 분기로 재개해 오너에게 말을 걸거나 계속 기다릴 수 있다. 이게 오너가 원한 "왜 안 둬" 흐름이다.

### 2.5 park watcher — 오너 수 기다리기의 실체

`browser_auth`는 증거 생산자가 이미 있다(오너가 OTP 제출 → verifier). **오너 수에는 생산자가 없다.** 그래서 park가 스스로 감시자를 소유해야 한다.

```python
@dataclass(frozen=True, slots=True)
class ParkWatchSpec:
    kind: str                  # "http_json" | "browser_condition"
    target: Mapping            # url+json_path / browser session+selector+text
    interval_seconds: int      # 기본 1
    deadline_at: datetime
```

watcher는 **백엔드 프로세스 안에서** 돈다(턴 안이 아님 — 턴은 이미 park로 닫혔다). 조건 충족 → `commit_park_evidence(verdict="condition_met")`. deadline 도달 → `verdict="timed_out"`. watcher가 죽으면 → deadline이 안전망(좀비 방지).

이게 2026-12-02 오목 실측에서 1.9초에 깨어난 long-poll과 같은 원리인데, **상태를 프로세스 밖에 두고 감시자를 서버가 소유**한다는 점이 다르다. 셸 타임아웃·재시작·viewport 교체에 안 죽는다.

### 2.6 AI 표면 `park` 도구

```
park(action="wait",
     condition={kind:"http_json", url:"http://127.0.0.1:PORT/state", json_path:"move_count", changed_from:7},
     deadline_seconds=600,
     on_timeout="resume")
```

**불변식: 생산자를 명명할 수 없는 park는 거부한다.** 조건이든, webhook이든, verifier든 최소 1개. 이게 "AI가 스스로 잠들고 아무도 못 깨우는" 실패를 구조적으로 막는다.

`deadline_seconds`도 필수. 무기한 금지.

## 3. 안전 불변식

1. **`ExecutionRecoveryDisposition`에 새 값을 추가하지 않는다.** `RECURSION_HITL_PARKED`를 그대로 쓴다. 재시작 복구 8곳이 이 값에 배선돼 있다. 새 값을 넣으면 재시작 시 parked가 미분류로 떨어져 유실된다.
2. **툴 절단점 판정(`_assert_exact_tool_cut`)을 약화하지 않는다.** "정확히 하나의 미해결 툴 발생"이 park의 안전 기반이다.
3. **consume-once를 유지한다.** 재생은 fail-closed.
4. **기존 OTP 경로의 판정 로직을 바꾸지 않는다.** `matches_browser_auth_tool_args`는 이동만 하고 의미 불변.
5. **park는 툴 결과를 반환하지 않는다.** `BrowserAuthWaitOffered`(BaseException)로 툴 디스패치를 중단하는 현재 방식 유지 — 정상 툴 결과로 새면 모델이 "이미 됐다"고 오독한다.
6. **park 중에는 lease/slot을 반납한다.** 붙잡으면 세션이 막힌다.

## 4. 마이그레이션 순서 (각 단계 독립 검증)

| 단계 | 내용 | 검증 |
|---|---|---|
| M1 | `ParkWait`/`ParkKind` 계약 + `browser_auth`를 첫 구현체로 등록. **동작 변화 0** (기존 함수는 새 계약으로 위임) | 기존 `test_browser_auth_*` 전부 통과 + 실 OTP 1회 |
| M2 | `commit_park_evidence` 도입, `coordinate_verified_browser_auth`를 이것의 얇은 래퍼로 | OTP 재개 실측 + `test_browser_auth_execution_continuation_contract` |
| M3 | `park_watcher` (http_json) + `park` 도구 | 로컬 판 서버로 "안 두고 기다렸다 깨어남" 실측 |
| M4 | `browser_condition` watcher | visible 브라우저에서 오너 클릭 감지 실측 |
| M5 | `browser_auth_wait`의 손수 저널 경로를 `commit_transition`으로 이관 | 저널 이벤트 시퀀스 동등성 대조 |

M1~M2가 "일반화"의 본체고, M3~M4가 "오너 수 기다리기"의 신규 능력이다. M5는 부채 상환(급하지 않음).

## 5. 오목 시나리오 매핑

```
1. AI: 판 서버에 상태 버전 확인 (move_count=7)
2. AI: park(condition={http_json, /state, move_count, changed_from:7}, deadline=600s)
   → park core: checkpoint + wait admission + slot release + INTERRUPTED(parked)
   → 턴 종료. 스트리밍 안 붙잡음. 토큰 안 씀.
3. 오너가 둔다 → /state move_count=8
4. watcher(1초 간격) 감지 → commit_park_evidence(condition_met)
   → successor 실행 생성 + 같은 세션 continuation admission
5. AI 깨어남: pre_wait_transcript 복원 + 판 상태 재조회 → 착수
6. 600초 동안 안 두면 → verdict=timed_out → successor가 "아직 안 두셨어요" 분기
```

백엔드 재시작이 중간에 나도: parked 상태는 durable, watcher는 deadline 기준으로 재무장, successor는 admission이 재개. 2026-12-03 실증(재시작→세이브→자동재개→완주)과 같은 경로를 탄다.

## 6. 리스크와 반증 계획

| 리스크 | 왜 위험 | 반증/완화 |
|---|---|---|
| watcher가 조용히 죽어 park 방치 | 좀비 park (HITL 8.8일 사고 재판) | deadline 필수 + startup_recovery가 만료 park를 timed_out으로 정산하는지 실측 |
| M5 이관 중 저널 시퀀스 어긋남 | 재개 검증 실패 → 턴 유실 | 이관 전후 저널 이벤트 시퀀스 덤프 대조 |
| park 남용 (AI가 자주 잠듦) | 오너 체감 "일 안 함" | park는 툴 1회 = 1 park, deadline 상한, 로그에 park 사유 기록 |
| `subject` 불투명화로 인증 검증 약화 | 보안 회귀 | OTP kind의 `matches_occurrence`는 기존 키 집합 완전 일치 유지 |
| 재시작 복구가 새 kind를 미분류 | parked 유실 | disposition 재사용(불변식 1)로 구조적 차단 |

## 7. 하지 않을 것

- **네 번째 park 경로를 만들지 않는다.** graph/recursion HITL을 이번에 합치지도 않는다(별도 판단, 회귀 범위가 다름).
- **`runtime_wake`로 parked 실행을 깨우지 않는다.** parked는 `INTERRUPTED`라 `existing_execution` 검증(`runtime_wake_dispatch.py:188` RUNNING 요구)에서 거부된다. 깨우는 것은 evidence ingress의 successor다. (`runtime_wake`는 *살아있는* 턴에 입력 주입 = 스티어링용. 별개 결함.)
- **입력 이벤트(keydown/mousedown)로 깨우지 않는다.** "수를 뒀다"와 "스크롤했다"를 구분 못 한다. 상태 변화가 사건이다.
- **`self_trigger`의 `runtime_wake` 스키마 구멍을 이번에 고치지 않는다.** 별개 결함(manifest가 광고, 도구는 미지원). 별도 티켓.

## 8. 다음 결정 지점

M1 착수 전 Owner 확인이 필요한 것:
- `park` 도구를 AI에게 열 것인가, 아니면 특정 표면(오목 같은 게임 런타임)에만 열 것인가 — 자율 park는 강력하지만 남용 표면이다.
- watcher 최소 간격(1초?)과 최대 deadline(10분? 1시간?)의 기본값.
