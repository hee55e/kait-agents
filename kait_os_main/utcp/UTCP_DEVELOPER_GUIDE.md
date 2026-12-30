# UTCP Developer Guide

**Version**: 7.0 (Architecture-First Contract)
**Philosophy**: Understand the engine, then write the JSON.

이 문서는 도구를 "빨리" 만드는 문서가 아니라,
도구를 "다시 고치지 않게" 만드는 운영 계약 문서다.

---

## 0. Scope And SSOT

### 0.1 이 문서가 보장하는 것

- 도구 실행 엔진이 어떻게 동작하는지 완전히 이해할 수 있다.
- UI에서 JSON만으로 도구를 만들 수 있다.
- AI(Toolsmith)로 도구를 만들 때 반복 수정 없이 검증 루프를 탈 수 있다.
- 플러그인/핸들러 개발 시 계약/거버넌스/CI 기준을 동일하게 맞출 수 있다.
- 문서의 설명은 현재 런타임 코드/테스트와 충돌하지 않도록 유지한다.

### 0.2 코드 기준 SSOT

- UTCP 매뉴얼: `kait_os_main/utcp/categories/**.json`
- 실행 엔진 파이프라인: `kait_os_main/tools/tool_executor_parts/core/runtime/pipeline.py`
- 실행 위임(provider 라우팅): `kait_os_main/tools/tool_executor_parts/core/execution/delegation.py`
- 실행 preflight (인자 준비/env 해석): `kait_os_main/tools/tool_executor_parts/core/preflight/preparation.py`
- 인자/환경 표현식 해석: `kait_os_main/tools/processing/argument_processor.py`
- 실행 잠금 정책: `kait_os_main/tools/execution_lock_policy.py`, `kait_os_main/services/tools/execution_lock.py`
- 결과 계약 판정: `kait_os_main/tools/tool_executor_parts/core/contracts/result_contracts.py`
- 핸들러 레지스트리: `kait_os_main/tools/handlers/registry.py`
- Toolsmith 통합 핸들러: `kait_os_main/tools/handlers/ai_builder/toolsmith/unified.py`
- Toolsmith plan/apply: `kait_os_main/tools/handlers/ai_builder/toolsmith/workflow_plan.py`, `workflow_apply.py`
- Toolsmith 계약 SSOT: `kait_os_main/tools/handlers/ai_builder/toolsmith/apply_contract.py`
- provider 허용 계약: `kait_os_main/config/provider_contract.py`
- output_type SSOT: `kait_os_main/config/tool_output_type.py`
- Tool pack map 인덱스: `kait_os_main/utcp/TOOL_PACK_MAP_INDEX.md`
- AI OS Exclusive map: `kait_os_main/utcp/TOOL_PACK_MAP_AI_OS_EXCLUSIVE.md`
- Native Connector map: `kait_os_main/utcp/TOOL_PACK_MAP_NATIVE_CONNECTORS.md`
- 아키텍처 라우팅: `KAIT DOCS/0. 아키텍처/ARCHITECTURE_DOCS_MANIFEST.json`, `KAIT DOCS/KAIT_OS_MAIN_ARCHITECTURE.md`, `KAIT DOCS/KAIT_OS_MAIN_ARCHITECTURE_REFERENCE.md`

문서와 코드가 충돌하면 코드가 우선이다.
정적 목록처럼 보이는 내용도 코드에서 동적으로 수집/정규화될 수 있으면 그 사실을 그대로 문서화한다.

### 0.3 이 문서가 하지 않는 것

- Toolsmith JSON 필드를 전부 다시 복사한 shadow manual을 만들지 않는다.
- handler manifest, provider metadata, category.json을 여기서 재정의하지 않는다.
- 테스트가 이미 강제하는 문자열을 다른 표현으로 바꿔 의미를 흐리지 않는다.
- `categories/` 디렉토리의 현재 파일/도구 목록을 나열하지 않는다. 이는 동적이며 런타임 메타가 진실이다.

핵심은 **소유권, 불변식, 실행 정신모델**을 설명하는 것이다.

---

## 1. Role-Based Entry

| 대상 | 우선 읽기 | 완료 기준 |
|---|---|---|
| UI 도구 제작자 | 2, 3, 4, 5, 7, 11, 12, 13 | JSON 한 번 작성으로 dry-run 통과 |
| AI/Toolsmith 사용자 | 2, 3, 4, 6, 7, 8, 11, 12, 13 | plan/apply 루프에서 재수정 최소화 |
| 플러그인/핸들러 개발자 | 2, 3, 7, 8, 9, 10, 11, 12, 13 | 새 구현이 기존 계약/CI를 깨지 않음 |

### 1.1 Tool Surface Router

도구를 새로 만들거나 기존 도메인을 통합할 때는 먼저 표면 종류를 결정한다.

- atomic / granular surface 설계
- unified action surface 설계
- main AI 노출 vs executor 노출 분리

위 세 가지는 이 문서에서 상세 반복하지 않는다. canonical 설계 규칙은 아래 문서를 따른다.

- `kait_os_main/utcp/UTCP_TOOL_SURFACE_GUIDE.md`

---

## 2. Non-Negotiables

- 최소 계약 우선: 핵심 인자만 먼저 정의한다.
- 중복 금지: 같은 의미를 여러 키/도구로 반복 정의하지 않는다.
- 메타데이터 절제: 소비자가 쓰지 않는 메타데이터는 넣지 않는다.
- 자동보정 의존 금지: "생성 후 수동 패치" 전제를 만들지 않는다.
- 문서 권고가 아니라 CI 차단 규칙으로 운영한다.
- **JSON 우선 원칙**: UTCP는 먼저 `categories/**.json`으로 만든다.
- **핸들러 최후 수단 원칙**: `http/https` 또는 기존 provider로 해결 불가가 입증될 때만 신규 handler를 만든다.
- **가짜/환각 도구 금지 원칙**:
  - 실존 API/실행 가능한 백엔드가 확인되지 않은 상태에서 "작동하는 도구"로 등록하지 않는다.
  - 임의 placeholder 환경변수(`WORK_ASSISTANT_API_*` 같은 가상 계약)를 실존 API처럼 제시하지 않는다.
  - 내부 게이트웨이 전제 도구는 `internal/integration_gateway` 등으로 명시하고, 구현 위치/운영 주체/헬스체크 경로를 같이 문서화한다.
  - 미연결/미구현 상태면 도구 상태를 `draft`로 취급하고 프로덕션 카테고리로 배포하지 않는다.
  - 실패 메시지는 반드시 원인형으로 노출한다. 예: `Missing required env key: ...` (파라미터 오해석 금지).
- **범용 핸들러 무결성 원칙**:
  - `http/http_handler.py` 같은 범용 레이어에 공급자 전용 분기(예: Slack/Notion/Todoist 전용 if/URL 하드코딩)를 넣지 않는다.
  - 공급자 전용 preflight/권한/예외 매핑은 도구 JSON/도메인 핸들러/플러그인으로 분리한다.
  - 단기 핫픽스라도 범용 레이어 오염으로 해결하지 않는다(문제는 도메인 레이어에서 고친다).
- **포맷터 범용성 원칙**:
  - 도구 1개 전용 formatter 파일을 추가하지 않는다(원툴 하드코딩 금지).
  - 우선순위는 `outputs` 스키마 정제 -> 범용 post-processor -> segment/typed output 표현 순으로 적용한다.
  - post-processor가 필요하면 JSON 설정 기반 범용 formatter(`structured_envelope` 등)를 우선 사용한다.
  - 공급자 전용 변환 로직을 formatter/핸들러 공통 레이어에 넣지 않는다. 도구 JSON 매핑 또는 도메인 레이어에서 처리한다.
  - Python 코드(`result_processor.py`, `tools/processing/*.py`, `tools/handlers/filesystem/writing/code_validator.py`)를 변경했으면 백엔드 재시작을 요구한다. JSON 도구 정의 변경은 런타임 리로드 경로를 우선 사용한다.
- **카테고리 구조 현실 규칙(오해 방지)**:
  - `categories/` 디렉토리 구조는 런타임 동작의 기준이 아니다. 런타임은 도구 JSON의 `category`, `_category` 메타를 기준으로 동작한다.
  - 카테고리는 언제든 추가/변경/재편될 수 있는 동적 구조다. 파일 경로나 디렉토리명을 계약으로 하드코딩하지 않는다.
  - 디렉토리 rename/move 후 일부 기능만 깨지면 원인은 **죽은 하드코딩 잔재**로 본다. 구조를 고정하는 것이 아니라 하드코딩을 제거한다.

### 2.1 제작 시작 전 필수 스캔

아래를 먼저 확인하고 설계를 시작한다.

1. 기존 카테고리/도구 중복 여부
   - `kait_os_main/utcp/categories/**` (tool_manager로 조회 권장)
2. 사용 가능한 provider/handler
   - `kait_os_main/tools/handlers/**/manifest.json`
3. provider 허용 계약
   - `kait_os_main/config/provider_contract.py`
4. output_type 계약
   - `kait_os_main/config/tool_output_type.py`
5. 거버넌스 게이트
   - `kait_os_main/tests/test_utcp_contract_governance_gates.py`

권장 명령:

```bash
rg --files kait_os_main/tools/handlers -g 'manifest.json'
rg -n '"provider_type"|"output_type"' kait_os_main/utcp/categories/**/*.json
```

### 2.2 프로토콜 선택 순서 (Fail-Closed)

1. `http/https`로 구현 가능한가?
2. 기존 provider(`graphql`, `cli`, `mcp`, `native`, `websocket`, `sse` 등)로 해결 가능한가?
3. 둘 다 불가능한가?
   - 이때만 신규 handler 제안 가능(근거 + 테스트 + 문서 매핑 필수)

### 2.3 카테고리 트리 설계 규칙

- 도메인 루트 + 책임 분리 하위 폴더를 사용한다.
  - 예: `filesystem/core`, `filesystem/sub`, `filesystem/legacy`
- 권장 구조:
  - `core`: canonical 도구(실행 경로 기본)
  - `sub`/`extensions`: 확장 기능
  - `legacy`: deprecated/호환 유지 경로
- 기능당 canonical 도구 1개를 먼저 정하고 alias 확산을 금지한다.

### 2.4 실무 완주 기준

- JSON 생성으로 끝내지 않는다.
- 최소 완료 조건:
  - preflight(필수 env/API 키/권한)
  - dry-run
  - real apply
  - smoke/E2E
  - CI/계약 테스트 통과
  - 문서-코드-테스트 매핑 동기화

### 2.5 API 실존/자격증명 확인 게이트 (필수)

도구 제작 전에 아래를 먼저 확인한다.

1. 이 도구가 붙을 대상이 **공식 API**인지, **내부 게이트웨이 API**인지 확정
2. 공식 API면 공식 문서 URL + 인증 방식(OAuth/API Key) 명시
3. 내부 게이트웨이면 실제 베이스 URL/소유 팀/배포 환경/헬스체크 경로 명시
4. 필수 env 키가 실제로 등록됐는지 확인 (없으면 제작 진행 중단)
5. dry-run 결과와 real-call 결과를 각각 증빙

위 1~5가 비어 있으면 "완료"로 간주하지 않는다.

### 2.6 Layer Purity Gate (필수)

다음 규칙을 통과하지 못하면 설계가 잘못된 것이다.

1. 문제의 책임 레이어가 어디인지 먼저 고정한다.
   - 프로토콜 공통 문제: 범용 handler
   - 공급자/도메인 문제: 도메인 handler, connector, tool JSON
2. 공급자 전용 로직은 범용 handler에 넣지 않는다.
3. 예외/권한/스코프 안내는 가능하면 도구 설명/metadata/도메인 테스트로 표현한다.
4. 범용 handler 수정 PR에서 공급자 고유 문자열(`slack.com`, `notion`, `todoist` 등)이 등장하면 설계 재검토한다.

### 2.7 Category Path Flex Gate (필수)

카테고리 구조 변경(rename/move/new tree) 관련 결함을 "죽은 하드코딩"으로 조기 차단한다.

1. 하드코딩 스캔
   - 카테고리 경로 고정 문자열(`ai_builder/...` 등), 절대 경로, 특정 디렉토리명 equality 비교를 검색한다.
2. 허용 패턴으로 치환
   - equality 하드코딩 대신 canonicalize + suffix 매칭(`endswith("/toolsmith")`) 또는 manifest 기반 동적 탐색으로 바꾼다.
3. 원인 명명 규칙
   - rename/move가 가능하고 일부 분기만 실패하면 "구조 의존성"이 아니라 "하드코딩 잔재"로 기록한다.
4. 회귀 테스트
   - 카테고리 roundtrip/결과 계약 테스트를 통과시켜야 머지한다.
5. Chaos Rename Drill (권장)
   - 임의 카테고리 루트명을 바꿔도(예: `ai_builder -> x_builder`) 도구 로드/실행/UI 카테고리 트리가 유지되는지 확인한다.
6. 테스트 실패 해석 규칙
   - rename/move 이후 테스트가 깨지면 "구조를 고정"하지 않는다.
   - 먼저 테스트 가정이 경로 하드코딩인지 검증하고, 하드코딩 테스트면 테스트를 수정한다.
   - 정책적으로 고정되어야 하는 계약(권한 정책 키, 의도된 canonical 이름)만 예외적으로 고정 테스트를 유지한다.

권장 명령:

```bash
rg -n "ai_builder/|workspace_manager|corpus_manager|toolsmith" kait_os_main/tools
pytest -q kait_os_main/tests/toolsmith/test_toolsmith_category_roundtrip.py \
  kait_os_main/tests/test_tool_executor_result_contracts.py
```

### 2.8 Conflict-to-Evidence Gate (필수)

핵심은 "환각 여부 라벨링"이 아니라, 충돌 시 사고를 검증 모드로 전환해 재발을 막는 것이다.

1. 트리거
   - 사용자 반박이 반복되거나, 설명과 런타임 결과가 1회 이상 불일치할 때 즉시 발동한다.
2. 이중 가설 선언
   - 사용자 주장과 개발자(또는 AI) 주장을 각각 가설 A/B로 명시하고, 둘 다 검증 대상으로 둔다.
3. 최소 반증 실험
   - 파일/라인 증거 또는 최소 재현 테스트를 먼저 만든다.
   - 근거 없는 "구조 의존성/정책/제약" 단정은 금지한다.
4. 판정 규칙
   - A/B 중 반증된 가설은 즉시 폐기하고, 문서/코드/테스트에서 모순 문장을 제거한다.
   - 일부만 깨지면 구조 법칙으로 승격하지 말고 하드코딩 잔재/테스트 가정/환경 누락으로 분해한다.
5. 재발 방지
   - 이번 충돌에서 얻은 교정 규칙을 Non-Negotiables 또는 회귀 테스트에 반영한다.
   - "이번 건만 예외 처리" 방식으로 끝내지 않는다.

---

## 3. Tool Execution Engine — 실행 엔진 완전 이해

**핵심 원칙**: 도구 JSON을 잘 만들려면 런타임이 그 JSON을 어떻게 실행하는지 알아야 한다.
모든 도구 실행은 단일 파이프라인을 통과한다.

### 3.1 실행 파이프라인 전체 흐름

```
호출자 (AI / 그래프 / API)
        │
        ▼
[execute_tool_by_name]                        ← pipeline.py
  1. tool_registry에서 UTCP manual(JSON) 조회
  2. execute(manual, args) 위임
     ※ manual 미발견 시 profile별 안내 메시지가 보강될 수 있음
        │
        ▼
[execute(manual, args)]
  3. _normalize_inputs(args)                  ← protobuf → dict 정규화
  4. _normalize_runtime_tool_args(...)        ← shell 등 런타임 특수 정규화
  5. _enforce_policy(manual, args)            ← HITL/승인/권한 정책 검사
  6. _resolve_execution_lock_spec(manual)     ← serial_execution/action lock 해석
        │ lock 획득 (distributed 요청 가능; backend 없으면 process-local fallback 가능)
        ▼
  7. dispatcher 분기?                         ← manual에 "dispatcher" 키 있으면
     YES → _handle_dispatcher(manual, args)
     NO  →
  8. _prepare_execution_arguments(manual, args)  ← preparation.py
     ├─ schema defaults 적용
     ├─ runtime defaults (_apply_runtime_defaults)
     ├─ input adapter (strict/lenient validation)
     ├─ env 변수 해석 (${env.KEY} → 실제 값)
     └─ 첨부파일 참조 해석
        │
        ▼
  9. _delegate_execution(manual, args, provider)  ← delegation.py
     ├─ implementation.type == "python"?
     │    YES → _execute_user_code_sandboxed
     ├─ handler_registry.has_handler(provider_type) or provider_type in {"http", "https"}?
     │    YES → _execute_via_registry (핸들러 인스턴스 → execute)
     └─ NO  → _execute_custom_provider → ToolExecutionError
        │
        ▼
 10. normalize_tool_result_value(result)      ← 결과 정규화
 11. _raise_if_execution_failed(result)       ← 구조화 실패 판정
 12. result_processor.process_result(...)     ← output_type별 후처리
 13. _attach_execution_timing(result)         ← _t / meta.duration_ms 주입
        │
        ▼
최종 결과 반환
```

### 3.2 핸들러 레지스트리 — provider_type → 핸들러 연결 메커니즘

핸들러는 `if-else` 체인이 아니라 **manifest 기반 동적 등록**으로 연결된다.

```
tools/handlers/
  http/
    manifest.json        ← provider_types: ["http", "https"]
    http_handler.py      ← class HTTPHandler(BaseHandler)
  native/
    manifest.json        ← provider_types: ["native"]
    native_handler.py
  graphql/
    manifest.json        ← provider_types: ["graphql"]
    graphql_handler.py
  ...
```

**등록 흐름:**
1. `registry.py`가 `handlers/**/manifest.json`을 재귀 스캔
2. manifest의 `provider_types` 배열을 읽어 `provider_type → HandlerClass` 맵 구성
3. `provider_contract.py`의 `_collect_handler_manifest_provider_types()`가 동일 manifest를 스캔해 allowed types 동적 갱신

**따라서**: 새 handler를 추가하려면 유효한 `manifest.json`(`handler_name`, `provider_types`, `entry_point`, `class_name`)과 `BaseHandler` subclass 구현이 필요하다. `provider_types`는 `provider_type → HandlerClass` 매핑을 만드는 핵심 필드지만, 그것만으로 충분한 것은 아니다. 한 manifest의 `additional_handlers`도 레지스트리에 포함될 수 있다. 코드에 provider 이름을 하드코딩할 필요는 없다.

**실행 위임 로직 (delegation.py 요약):**

```python
# 1. implementation.type == "python" → 샌드박스 실행
if implementation.get("type") == "python" and implementation.get("code"):
    return await _execute_user_code_sandboxed(...)

# 2. 레지스트리에 핸들러가 있거나 http/https 호환 경로면 → 핸들러 실행
if handler_registry.has_handler(provider_type) or provider_type in {"http", "https"}:
    return await _execute_via_registry(...)

# 3. 없으면 → ToolExecutionError (알 수 없는 provider_type)
raise ToolExecutionError(f"Unknown provider type: {provider_type}")
```

`provider_type`가 비어 있으면 legacy `manual.handler` 기반 native/http fallback이 존재한다. 신규 manual은 이 fallback에 기대지 말고 `tool_provider.provider_type`을 명시한다.

### 3.3 실행 결과 계약 — 성공/실패 판정 메커니즘

결과가 Python exception을 던지는 것이 항상 실패가 아니다. 실행 결과 판정은 `result_contracts.py`의 `inspect_result_contract()`가 수행한다.

**실패 판정 조건 (다음 중 하나라도 True면 실패):**
```python
failed = (
    success is False                          # {"success": false}
    or ok is False                            # {"ok": false}
    or bool(error_code)                       # {"error_code": "..."}
    or (status == "error" and success is not True and ok is not True)
    or ((has_error or has_error_message) and success is None and ok is None)
)
```

**구조화 실패 passthrough** — 정확한 집합은 `result_contracts.py::_should_passthrough_structured_failure()`가 소유한다. 현재 대표 범위는 다음과 같다:
- `filesystem` / `filesystem/*`
- `assets` / `assets/*`
- `agent` / `agent/*`
- `viewport` / `viewport/*`
- `planning` / `planning/*`
- `browser` / `browser/*` / `*/browser/*`
- `terminal` / `terminal/*`
- `multimedia` / `multimedia/*`, `video_editing` / `video_editing/*`
- `codex_compat` / `codex_compat/*`
- `corpus_manager` / `*/corpus_manager/*`

일부 passthrough는 `category`가 아니라 `metadata.output_type`(`terminal`, `app`/`artifact`→`viewport`, `planning`, `browser`, `multimedia`)에서 유도된다. 이 계열 도구는 `success: false`나 `ok: false`가 와도 Python exception 대신 구조화된 에러 dict가 반환될 수 있다. 호출자(AI/에이전트)가 실패 내용을 읽고 다음 행동을 결정할 수 있어야 하기 때문이다.

**결과 envelope 최소 형태:**
```json
{
  "success": true,          // 또는 false (`ok`도 compatibility 판정에 사용됨)
  "data": { ... }           // 실제 결과
}
```

Provider-visible 결과에는 부재 optional 필드를 `null`로 채우지 않는다. Handler/raw compatibility envelope의
`error_code`, `error_message`, `error_detail`, `error_details`, `retriable`은 input-only alias다. UTCP `outputs`와
모델-visible/public projection의 실패 사실은 `error` 객체 하나가 소유하며, 허용 필드는 `code`, `message`,
`hint`, `type`, `retryable`, `retry_after_ms`, `details`, 필수 필드는 `message` 하나다. `_t`, `duration_ms`,
`trace_id`, `limits` 같은 실행 진단값은 raw/debug plane 소유이며 public projection에는 승격하지 않는다.

### 3.4 직렬화 실행 잠금 — serial_execution 메타 해석

`manual.metadata.serial_execution=true`는 명시적 직렬화 요청이다. 또한 `action_lock_enabled`가 켜진 action 통합 도구는 metadata 없이도 mutating action에 대해 lock spec을 만들 수 있다.

**잠금 결정 흐름:**
1. `resolve_tool_execution_lock_spec(manual, args, context, tool_name)` 호출
2. `serial_execution_mode=mutating`이면 read action은 잠금을 생략하고, mutating action만 잠글 수 있다.
3. `serial_execution_scope=distributed`는 분산 잠금을 **요청**한다. 실제 분산 보장은 DB/lock backend가 있고 `distributed_lock=false`가 아닐 때 성립한다.
4. distributed 요청이지만 DB/engine이 없으면 현재 실행 경로는 경고 후 process-local guard로 fallback할 수 있다.
5. lock spec 해석 실패는 가능한 경우 `build_fallback_execution_lock_spec(...)`로 fallback serial guard를 만든다. 실제 lock 획득 timeout/오류는 실행 실패로 전파된다.

**도구 JSON에서의 선언:**
```json
{
  "metadata": {
    "serial_execution": true,
    "serial_execution_mode": "mutating",
    "serial_execution_scope": "distributed"
  }
}
```

### 3.5 환경 변수 해석 — ${env.KEY} 동작 방식

`preparation.py`의 `_prepare_execution_arguments`가 실행 전 모든 인자 트리를 순회하며 `${env.KEY}` 토큰을 실제 값으로 대체한다.

- 탐색 예산: 노드 최대 `_ENV_SCAN_NODE_BUDGET = 20000`개
- 해석 대상: `tool_provider` 내 `url_template`, `headers`, `query`, `body_template` 등
- 미등록 키: `env_keys`/`required_env_by_action`로 요구된 키면 preflight 에러, 단순 `${env.KEY}` 템플릿이면 unresolved token이 남을 수 있음
- 필수 env는 `env_keys` 또는 action별 `metadata.required_env_by_action`으로 명시해야 실행 전 감지 가능

---

## 4. Authoring Modes And SSOT Ownership

### 4.1 두 가지 authoring mode

UTCP authoring에는 실무적으로 두 가지 경로가 있다.

1. **Manual JSON authoring**
   - 최종 산출물 owner는 `kait_os_main/utcp/categories/**.json`
   - 가장 직접적이고 예측 가능한 경로다.
   - provider, inputs, outputs, metadata를 사람이 명시적으로 고정한다.

2. **Toolsmith authoring**
   - `toolsmith`/`toolsmith_plan_tool`/`toolsmith_apply_tool`이 보조한다.
   - plan/apply contract, provider profile, autofill, validation hint는 코드가 생성한다.
   - 그래도 최종 저장/실행 대상은 결국 UTCP manual JSON이다.

핵심: **Toolsmith는 authoring assistant이고, manual JSON은 runtime asset이다.**

### 4.2 무엇이 어디의 SSOT인가

| 주제 | SSOT | 이 문서의 역할 |
|---|---|---|
| 도구 매뉴얼 구조 | `kait_os_main/utcp/categories/**.json` | 최소 작성 원칙과 해석 규칙 설명 |
| 실행 파이프라인 | `kait_os_main/tools/tool_executor_parts/` | 단계별 동작 설명 |
| 핸들러 등록/라우팅 | `kait_os_main/tools/handlers/registry.py` | manifest 기반 동적 등록 설명 |
| provider 허용/정규화 | `kait_os_main/config/provider_contract.py` | 동적/내부/unsafe 구분 설명 |
| output_type canonical set | `kait_os_main/config/tool_output_type.py` | UI/runtime 의미 설명 |
| 결과 실패 판정 계약 | `kait_os_main/tools/tool_executor_parts/core/contracts/result_contracts.py` | passthrough 카테고리/판정 로직 설명 |
| Toolsmith apply 입력 계약 | `kait_os_main/tools/handlers/ai_builder/toolsmith/apply_contract.py` | required/provider profile ownership 설명 |
| category roundtrip truth | tool manual `category`, `_category`, `category.json`, roundtrip tests | 폴더명 superstition 금지 |

### 4.3 shadow manual 금지

다음은 여기서 다시 소유하지 않는다.

- Toolsmith의 모든 `build_spec` 필드 전체 목록
- 모든 provider의 정적 허용 목록
- 모든 category profile/tool tier 목록

이 문서는 **왜 그렇게 동작하는지**만 설명하고,
세부 필드/프로필/허용 타입은 owner code에서 읽는다.

---

## 5. Minimal Contract Template

```json
{
  "name": "tool_name",
  "display_name": "Tool Name",
  "description": "What this tool does in one sentence",
  "category": "domain/subdomain",
  "version": "1.0.0",
  "tool_provider": {
    "provider_type": "http"
  },
  "inputs": {
    "type": "object",
    "properties": {},
    "required": []
  },
  "outputs": {
    "type": "object",
    "properties": {}
  }
}
```

선택 필드:

- `env_keys`, `metadata`, `tags`, `examples`, `icon_url`

선택 필드는 필요할 때만 추가한다.

### 5.1 최소 작성 순서

1. 도구 목적을 1문장으로 고정
2. `name/category/provider_type`를 먼저 확정
3. `inputs.required`를 1~3개로 제한
4. 나머지는 `options` 또는 provider-specific optional field로 이동
5. `outputs`는 바로 소비 가능한 업무 필드만 남김
6. mutating 도구는 `metadata.serial_execution*` 여부를 먼저 결정
7. `metadata.output_type`가 필요하면 canonical value만 사용
8. env 키를 `env_keys`로 명시
9. dry-run/smoke/CI로 검증

---

## 6. Contract Budget (인지 비용 예산)

### 6.1 입력 예산

- 필수 인자: 1~3개 권장
- 선택 인자: 5개 초과 시 `options` 또는 action/provider 하위 구조로 이동
- 공통 guardrail(`max_nodes`, `max_total_bytes`, `time_budget_ms`, `max_results`)는 `options.guardrails`로 수렴

### 6.2 출력 예산

- 기본 응답 크기 목표: 4KB
- 리스트 응답은 기본 `limit` 필수 (권장 20~50)
- `outputs_schema={"result": {"type": "object"}}` 단독 형태는 프로덕션 금지
- 결과 payload에 디버그/추적 메타데이터를 기본 포함하지 않는다

### 6.3 메타데이터 예산

- `metadata`는 렌더링/실행 정책에 필요한 최소 키만 사용
- 동일 의미 메타데이터 중복 키 금지
- `metadata.output_type`는 장식이 아니라 runtime/UI 계약이다
- 직렬화 정책이 필요할 때만 `metadata.serial_execution*`를 둔다

### 6.5 System One 선택 선언 (선택, `x-kait-choice-*`)

- 목적: 글을 쓰지 못하는 System One(Jev) 프로세서가 도구를 고르기만으로 호출할 수 있게, 각 인자의 값이 어디서 오는지 선언한다. 모델 중립 선언이며 `x-kait-` 접두사라 provider 스키마에서 제거된다(`core/llm_direct/utils/contracts/tool_schema.py`). LLM 동작은 바뀌지 않는다.
- `metadata["x-kait-choice-actions"]`: `{action: {"description", "optional"?, "group"?, "idle"?}}` 허용 목록. `group`은 쓸 `required_any` 묶음을 명시한다(기본: 출처가 모두 선언된 첫 묶음. browser `wait`는 `["time_ms"]`). `idle: true`는 세상이 바뀌기를 기다리기만 하는 동작이라 루프가 단계·정체로 세지 않고 `max_idle_steps`로 따로 제한한다. 선언이 없는 도구는 아무 동작도 제공하지 않는다(기본 거부). flat-action 도구는 `metadata.action_contract`의 `required`/`required_any`를 그대로 따른다.
- `metadata["x-kait-choice-observation"]`: 현재 상태를 보여 주는 호출(`{"action"?, "args"?, "text"?}`). 필수 인자는 `context` 출처여야 한다. `text`는 결과 payload의 점 경로 목록이며, 그 값들이 Jev가 보는 관찰 텍스트가 된다(browser: `snapshot.current_url`, `snapshot.current_title`, `snapshot.snapshot`).
- `metadata["x-kait-choice-bootstrap"]`: 관찰에 필요한 context가 없을 때 한 번 부르는 호출(`{"action"?, "args"?, "slots"?, "context"}`). `slots`는 인자←호출자 슬롯, `context`는 context 키←결과 payload 점 경로다(browser: `open` + `runtime=isolated`, `slots.url` → `session_id`).
- `inputs.properties.<arg>["x-kait-choice-source"]`: `{"from": "observation", "pattern"}`(이름 그룹 `id` 필수, `label` 선택), `{"from": "input"}`(호출자가 준 슬롯 값), `{"from": "context", "key"}`(루프가 가진 값, 예: 세션 id), `{"from": "values", "values"}`(고정 목록, 중복 금지). 선택 `instruction`은 Jev 질문 문구다.
- 필수 인자는 선언이나 스키마 `enum`이 있어야 한다. 선택 인자는 동작의 `optional`에 적힌 것만 묻는다. 잘못된 선언은 바인딩 시점에 실패한다(fail closed).
- 오너 코드: `kait_os_main/core/execution/processor_types/system_one/binding.py`. 검증: `pytest kait_os_main/tests/test_system_one_binding_contract.py -q`.

### 6.4 HITL/승인 키 운영 규칙 (선택)

- 기본값: 도구 JSON에 `metadata.risk_level`, `requires_approval`, `require_approval`를 넣지 않는다.
- 기본 정책: 승인은 런타임 정책(`ApprovalPolicy`, 권한 서비스, 커넥터 정책)에서 결정한다.
- 예외 허용: 신규 고위험 도구에서만 선택적으로 명시하며, 변경 이유와 영향 범위를 문서/PR에 같이 남긴다.
- 예외 허용: 입력 인자로 승인 토글을 기본 노출하지 않는다(필요 시 관리자/내부 전용 경로로 한정).
- 위험 어휘 구분(게이트 강제): `metadata.risk`(Studio가 읽는 별칭 `metadata.capability_risk` 포함)는 표시 라벨(`low`/`medium`/`high`/`critical`)이고 승인 입력이 아니다. 승인 입력은 `metadata.risk_level` 하나이며 값은 소문자 `safe`/`moderate`/`high`만 허용한다(`kait_os_main/core/permissions/approval_policy.py`). 이 중 승인 바닥을 만드는 값은 `high`뿐이다. 표시 라벨이 `high`/`critical`인 도구는 `metadata.risk_level`도 `high`여야 한다. 검증: `kait_os_main/tests/test_utcp_contract_governance_gates.py`.

---

## 7. UI JSON Quickstart (복붙용)

### 7.1 표현식 치트시트

| 패턴 | 의미 | 예시 위치 |
|---|---|---|
| `{param}` | URL path 변수 | `url_template` |
| `` | 입력 인자 참조 | `query`, `body_template`, `variables` |
| `${env.KEY}` | 사용자/시스템 환경변수 | `headers`, `query`, `body_template` |
| `` | 첨부 데이터 참조 | `body_template` |

### 7.2 HTTP 템플릿 (가장 흔한 케이스)

```json
{
  "name": "web_search_compact",
  "display_name": "Web Search Compact",
  "description": "Search web and return concise results",
  "category": "web_search/custom",
  "version": "1.0.0",
  "tool_provider": {
    "provider_type": "http",
    "method": "GET",
    "url_template": "https://api.example.com/search",
    "query": {
      "q": "",
      "limit": ""
    }
  },
  "inputs": {
    "type": "object",
    "properties": {
      "query": {"type": "string", "minLength": 1},
      "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5}
    },
    "required": ["query"]
  },
  "outputs": {
    "type": "object",
    "properties": {
      "results": {
        "type": "array",
        "maxItems": 20,
        "items": {
          "type": "object",
          "properties": {
            "title": {"type": "string"},
            "url": {"type": "string"},
            "summary": {"type": "string"}
          },
          "required": ["title", "url"]
        }
      }
    },
    "required": ["results"]
  },
  "env_keys": ["API_KEY"],
  "metadata": {
    "output_type": "default"
  }
}
```

### 7.3 고급 인자 분리 패턴

```json
{
  "inputs": {
    "type": "object",
    "properties": {
      "query": {"type": "string"},
      "options": {
        "type": "object",
        "properties": {
          "guardrails": {
            "type": "object",
            "properties": {
              "max_results": {"type": "integer", "default": 20},
              "time_budget_ms": {"type": "integer", "default": 3000}
            }
          }
        }
      }
    },
    "required": ["query"]
  }
}
```

### 7.4 자주 하는 실수 (금지)

- provider가 지원하지 않는 필드명을 임의로 추가
- required 인자 과다(인지 부하 증가)
- 출력 스키마를 `result: object` placeholder로 남김
- 같은 의미의 도구/인자를 여러 곳에 중복 선언
- `output_type`를 임의 문자열로 작성
- JSON만 만들고 preflight/smoke 없이 완료 처리

---

## 8. Provider Model, Output Type, And Runtime Semantics

### 8.1 provider_type는 정적 enum이 아니라 코드-정규화 계약이다

`provider_contract.py` 기준으로 provider type은 다음 원칙을 따른다.

- 입력 token은 먼저 lowercase canonical form으로 정규화된다.
- 허용 타입 집합은 정적 상수만이 아니라 metadata facade + handler manifest + 동적 runtime 정보를 합성한다.
- **`_collect_handler_manifest_provider_types()`가 `handlers/**/manifest.json`을 재귀 스캔해 allowed types를 동적으로 확장한다.**
- 따라서 문서에 provider 전체 목록을 박아두는 방식은 쉽게 drift 난다.

실무 규칙:

- 실제 허용 여부는 `list_allowed_provider_types(include_dynamic=True, include_internal=False)` 정신모델로 이해한다.
- 새 provider 추가/삭제 판단은 guide가 아니라 provider contract와 handler registry를 본다.

### 8.2 provider alias normalization

alias 의미는 두 층으로 나뉜다.

1. `apply_contract.py`는 Toolsmith authoring 입력을 canonical provider로 수렴시킨다.
   - `python` → `native`
   - `https` → `http`
   - `ws` / `wss` → `websocket`
2. `provider_contract.py`는 provider token을 lowercase로 정규화하고, metadata facade + handler manifest + 동적 runtime provider 목록을 합성해 허용 여부를 판단한다.

의미:

- 작성자는 관용 별칭을 줄 수 있지만, manual/테스트/문서는 가능하면 canonical 값을 사용한다.
- runtime handler manifest가 alias provider_type을 직접 등록할 수도 있으므로, alias 동작은 guide가 아니라 `apply_contract.py`, `provider_contract.py`, `handlers/**/manifest.json` 조합으로 확인한다.

### 8.3 internal-only provider와 unsafe provider

`provider_contract.py`에는 두 가지 중요한 구분이 있다.

1. **Internal-only provider** (`INTERNAL_ONLY_PROVIDER_TYPES`)
   - `ai_profile_manager`, `corpus_manager` 등
   - 핸들러에는 존재하지만 일반 사용자 tool provider로 노출되지 않는다.
   - `include_internal=False` 기준으로 listing/validation이 동작한다.

2. **Unsafe provider** (`UNSAFE_PROVIDER_TYPES`)
   - `native`, `shell`, `file`, `terminal`, `python_sandbox`
   - local code 실행, shell, file mutation, host state를 건드릴 수 있는 타입
   - UI 라벨이 아니라 정책/승인/검토 강도를 높이는 신호다.

### 8.4 output_type SSOT

`metadata.output_type`의 canonical set과 alias는 `kait_os_main/config/tool_output_type.py`가 소유한다.

**현재 canonical set:**
```
default, image, video, audio, artifact, app, browser, filesystem, terminal, command,
corpus, fetch, planning, visual_block, json, validation, analysis,
multimedia, version_list, app_version, special
```

**legacy alias:**
- `text` → `default`
- `image_generation` → `image`

핵심:
- `metadata.output_type`는 단순 라벨이 아니라 runtime/UI contract다.
- 일부 UI/실행 라우팅은 `output_type`에 실제로 의존한다.
- 임의 문자열을 새로 만들지 않는다. 새 타입이 필요하면 `tool_output_type.py`를 먼저 변경한다.

### 8.5 output_type를 써야 하는 때

- 결과를 UI가 다른 렌더링/동작으로 취급해야 할 때
- executor가 category 외에 명시적 타입으로 passthrough 판단을 해야 할 때
- API 소비자가 payload 의미를 문자열로 분기해야 할 때

그 외에는 `default`에 머무는 편이 낫다.

### 8.6 reload vs backend restart boundary

도구 개발에서 이 경계는 매우 중요하다.

- **JSON manual 변경**: 런타임 리로드 경로로 반영 가능한 영역이다.
- **Python runtime code 변경**: backend restart가 필요하다.

실무 예:

- `kait_os_main/utcp/categories/**.json` 수정 → reload 우선
- `tool_executor.py`, handler Python, formatter Python, result processor 수정 → restart 필요

보수적 운영 원칙:

- "JSON만 바꿨다"면 reload로 충분한지 확인
- "Python도 바꿨다"면 restart를 기본으로 간주

### 8.7 structured result/failure behavior

실행 결과는 항상 "예외를 던지면 실패" 모델이 아니다.
(Section 3.3 참조)

일부 카테고리는 **구조화된 실패 payload를 그대로 passthrough**한다.
이는 에이전트/AI가 실패 사유를 읽고 복구할 수 있도록 설계된 것이다.

**동작 이유 3가지:**
1. 대화/에이전트 루프가 실패 사유를 읽고 복구해야 하기 때문
2. Toolsmith plan/apply처럼 validation miss가 정상 플로우의 일부이기 때문
3. UI/public 소비자가 canonical `error.code`/`error.hint`/`error.retry_after_ms`를 직접 소비하기 때문. Legacy raw consumer의 top-level alias bridge는 새 manual output schema의 근거가 아니다.

설계 시 "raise 여부"보다 **error payload를 충분히 구조화했는가**가 더 중요할 때가 많다.

### 8.8 Shell vs Terminal UX Contract (실무 필수)

`shell`과 `terminal`은 둘 다 로컬 명령 실행처럼 보이지만 **UX 계약이 다르다.**
혼용하면 테스트는 통과해도 실사용에서 컨텍스트 낭비와 회수 실패가 생긴다.

#### 언제 `shell`을 써야 하는가

- 단발성 비대화형 명령/스크립트 실행
- 검증 지향 실행 (`run_and_wait`)
- background command + `status/logs/input/kill` 패턴
- PTY 상태 유지가 필요 없는 경우

권장 규칙:
- 직접 실행, 짧은 조회, 필요 시 background 전환 → `run`
- 테스트/빌드/회귀 확인처럼 완료와 증거 tail이 결과인 작업 → `run_and_wait`
- 오래 걸리거나 계속 떠 있어야 하는 작업 → `run(background=true)` 후 `status/logs/input/kill`
- `run_and_wait`는 `run`의 alias가 아니다. 완료까지 기다리고 `stdout_tail`/`stderr_tail`/`exit_code`/capture 중심 verification summary를 반환하는 별도 출력 계약이다.
- terminal처럼 action별 계약이 있는 도구는 선택된 action의 허용 필드 밖 값을 실행 전에 거절한다. public/model-facing schema는 flat action object를 기본으로 둔다.
- `status`에서 stdout/stderr tail 크기를 조절할 때는 `output_character_count`가 canonical이다. `return_logs_tail`은 `run`/`run_and_wait` 전용이다.

`shell`은 **비대화형 명령 실행과 완료 증거 수집**이 목적이지, 세션 상태 보존이 목적이 아니다.

#### 언제 `terminal`을 써야 하는가

- `cd` 이후 상태 유지가 필요한 연속 작업
- REPL/CLI/TUI처럼 PTY가 필요한 경우
- prompt 기반 상호작용
- 같은 세션에서 점진적으로 출력을 읽어야 하는 경우

권장 규칙:
- 먼저 `spawn`
- 이후 `send` / `read` / `export_buffer` / `close`
- 각 action에는 필요한 최소 필드만 보낸다. 예: `spawn={action, working_directory?}`, `send={action, terminal_id, input, wait_ms?}`, `read={action, terminal_id, wait_ms?}`, `export_buffer={action, terminal_id, capture_path}`, `close={action, terminal_id}`.
- AI 친화 출력이 목표면 기본 `ansi_mode='plain_text'`
- 긴 명령/채터링 CLI는 `collect_until` 또는 `wait_ms`를 명시

`terminal`은 **상태ful PTY 세션 운영**이 목적이다.

#### action payload fail-closed 규칙

- `terminal`은 flat `action` + action별 validation 계약을 SSOT로 삼는다.
- 선택된 action에 속하지 않는 field는 known cross-action field라도 실행 전에 `unsupported_arguments`로 거절한다.
- projection 노이즈를 런타임에서 조용히 제거하지 않는다. provider 변환과 호출 표면을 action별 최소 payload로 수렴시킨다.

#### `terminal` offset/reset_cursor 규칙

- `read`에서 `offset` 미지정 → 세션 커서 재사용
- `read`에서 오래된 `offset` + `reset_cursor=false` → 현재 커서로 clamp
- `send`는 기본적으로 **live tail 기준 snapshot**을 읽는다
- 과거 replay가 정말 필요할 때만 `offset` + `reset_cursor=true`
- `prompt_or_timeout` 사용 시 과거 prompt replay가 새 prompt처럼 보이지 않도록 구현/테스트를 반드시 둔다

회귀 테스트 최소 조건:
- stale offset clamp
- explicit replay with `reset_cursor=true`
- prompt 기반 read-after-send에서 historical prompt false-positive 없음

#### 응답 최소화 규칙

- `shell` foreground success는 stdout 중심으로 최소화한다

#### Foreground Auto-Background Fallback (Caliber Standard)
- `action=run`/`action=run_and_wait` foreground 호출은 기본 `wait_ms_before_async=15000`(15초)까지 동기적으로 기다린다.
- 15초를 넘겨 계속 실행 중이면 프로세스를 죽이지 말고 durable background command로 승격하고 `command_id`, `status=running`, `auto_background=true`, `wait_ms_before_async`를 반환해 대화가 블로킹되지 않게 한다.
- 호출자가 명시적으로 `wait_ms_before_async=0`을 준 경우에만 기존처럼 `timeout`까지 foreground에서 기다리고, timeout 시 tree-aware cleanup/timeout error를 반환한다.
- AI가 "백그라운드로 전환됨"을 최종 명령 성공으로 오인하지 않도록, auto-background 결과는 후속 `status`/`logs`/`kill`로 완료 여부를 확인해야 하는 running 상태여야 한다.

- `shell` foreground failure는 `exit_code/stdout/stderr`를 보존한다
- `terminal` send/read success는 `output` 중심으로 최소화한다
- debug/메타 필드는 `full` 또는 명시 옵션일 때만 증가시킨다

---

## 9. Toolsmith Surfaces And Response Semantics

### 9.1 Toolsmith unified surface 개요

`unified.py`는 두 개의 상위 진입점을 제공한다.

1. `toolsmith`
   - `auto_mint` + `manual_apply`를 묶는 단일 authoring surface
   - 내부적으로 plan/apply 흐름을 연결한다.

2. `tool_manager`
   - discovery / tree / info / bind / unbind / delete / env / categories / processor_tools를 묶는 관리 surface
   - authoring 자체보다 관리/조회/바인딩에 가깝다.

정신모델:

- `toolsmith` = 생성/수정 workflow entrypoint
- `tool_manager` = 관리/조회 workflow entrypoint

### 9.2 `toolsmith`와 `toolsmith_plan_tool` / `toolsmith_apply_tool` 관계

- `toolsmith`는 상위 UX surface다.
- `toolsmith_plan_tool`은 추천/clarification/build_spec_draft를 생성하는 계획 surface다.
- `toolsmith_apply_tool`은 create/update/reuse + optional bind/smoke를 수행하는 실행 surface다.
- 세부 필드 ownership은 `apply_contract.py`가 갖는다.

### 9.3 authoring mode 실무 선택법

- 빠른 탐색/의도 정제: `toolsmith(mode=auto_mint)`
- 명시적 스펙 적용: `toolsmith(mode=manual_apply)` 또는 `toolsmith_apply_tool`
- 추천 payload만 받고 싶음: `toolsmith_plan_tool`
- 관리 액션(list/tree/info/bind/delete 등): `tool_manager`
- 가장 낮은 수준에서 완전 통제: manual JSON authoring

### 9.4 `response_options`는 응답 shape 계약이다

Toolsmith 계열 surface는 `response_options`를 통해 응답 밀도와 부가 컨텍스트를 제어한다.

대표 의미:

- `verbosity`: compact vs verbose
- `include_provider_profiles`: provider profile 동봉 여부
- `include_input_contract`: apply/input contract 동봉 여부
- `include_utcp_guide`: compact guide 힌트 동봉 여부
- `include_apply_contract` / `include_apply_payload` / `include_plan_payload`: 디버깅/학습용 확장 응답
- `omit_null_fields`: null pruning 여부

중요: `response_options`는 기능 토글이 아니라 **응답 계약/크기/설명력** 토글이다.

### 9.5 Toolsmith strict 운영 기준

코드 기준 상태:

- `toolsmith.json`의 `strict_required` 입력 기본값은 `false`다.
- `workflow_plan.py`의 `recommended_apply_payload`는 `strict_required=true`를 권장한다.
- `unified.py`의 `auto_mint`는 내부 apply를 기본 `dry_run=true`로 시작한다. strict는 추천 payload 또는 명시 옵션으로 전달될 때 강제된다.
- `workflow_apply.py`는 `strict_required=false`의 create 경로에서 실행 가능한 최소값을 일부 autofill할 수 있다.

운영 정책:

- 탐색은 `dry_run=true`로 시작한다.
- 실제 반영 전에는 `strict_required=true` dry-run으로 provider별 required/any_of를 통과시킨다.
- 반영(`dry_run=false`)은 검토한 `resolved_build_spec` 또는 recommended payload를 재사용해 수행한다.

### 9.6 Toolsmith 결과를 읽는 법

Toolsmith 계열 응답은 성공/실패만 보지 말고 아래를 같이 본다.

- `error_code`, `error_detail`, `missing_fields`
- `provider_profile`, `required_fields_by_mode`
- `recommended_apply_payload`, `build_spec_draft`
- `action_trace`, `autofilled_fields`
- `warnings`, `next_steps`
- `response_options` echo

이 값들은 단순 디버그가 아니라 **다음 호출을 더 정확하게 만들기 위한 recovery surface**다.

---

## 10. Action Unified Tool Pattern And Concurrency Semantics

### 10.1 Action unified tool 기본 규칙

통합 액션 도구는 다음을 강제한다.

- 루트: `action` + 최소 공통 필드
- 액션별 차이: public schema는 flat `action` object로 유지하고, 세부 허용 필드/required/rejection 규칙은 `metadata.action_contract` 또는 handler validation으로 표현
- 하나의 canonical action만 노출하는 narrow subtool은 `metadata.action_contract={"style":"fixed","action":"<canonical_action>"}`를 선언한다. 이 값은 trusted manual contract이며 caller가 같은 이름의 `action` argument를 보내도 policy activation/resource admission 단계에서는 fixed action이 우선한다.
- 루트 과다 노출 금지
- action과 무관한 필드는 가능하면 보내지 않는다

### 10.2 `tool_manager`의 동시성 의미

`tool_manager.json` 기준:

- `metadata.serial_execution=false`
- `metadata.action_lock_enabled=false`

의미: 관리/조회 액션이 많고 action별 영향 범위가 다르므로, 호출자가 action semantics를 이해하고 필요한 경우 상위에서 직렬화해야 한다.

### 10.3 `toolsmith`의 동시성 의미

`toolsmith.json` 기준:

- `metadata.serial_execution=true`
- `metadata.serial_execution_mode=mutating`
- `metadata.serial_execution_scope=distributed`

의미: tool 생성/수정/재사용 흐름은 상태를 바꾸므로 기본 직렬화 대상이다. `distributed` scope는 전역 정합을 요청하는 계약이며, 실제 분산 보장은 lock backend가 사용 가능하고 opt-out되지 않았을 때 성립한다.

### 10.4 `process` scope는 명시적 예외다

현재 `plan.json`은 `serial_execution=true`, `serial_execution_mode=mutating`, `serial_execution_scope=distributed`, `distributed_lock=true` 계약을 가진다. `process` scope는 전역 정합이 필요 없고 단일 프로세스 직렬화만 충분할 때 선택하는 예외적 opt-in이다.

실무 규칙:

- 전역 정합이 필요하면 `serial_execution_scope=distributed`를 유지한다.
- 로컬 직렬화면 충분하다는 코드/테스트 근거가 있을 때만 `process`를 사용한다.
- 이유 없이 `serial_execution=false`로 내리지 않는다.

### 10.5 왜 `toolsmith`와 `tool_manager`를 같은 식으로 보면 안 되는가

둘 다 Toolsmith 계열이지만 소유 책임이 다르다.

- `toolsmith`: authoring workflow, 상태 변경 중심, 기본 직렬화 강함
- `tool_manager`: 관리/조회/보조 액션, lock opt-out 명시

중요한 런타임 경계:
- `bind_to_processor=true`는 DB의 `ProcessorUnit.allowed_tools`와 도구 discoverability를 갱신한다.
- `binding.py`는 현재 processor 객체가 실행 context에 있으면 그 객체의 `allowed_tools` projection도 갱신한다.
- `workflow_apply.py`의 apply 응답은 `availability.same_turn_hot_reload`와 `effective_from` 힌트를 반환한다. 이는 후속 discovery/binding snapshot에 대한 안내이며, 이미 provider로 발행된 단일 LLM 호출 payload를 되돌려 수정한다는 뜻이 아니다.
- LLM recursion/tool-function rebinding의 정확한 적용 시점은 UTCP manual이 아니라 LLM 실행/바인딩 runtime과 해당 테스트가 소유한다. 이 문서는 **이미 발행된 모델 호출 payload를 역변경하지 않는다**는 경계만 문서화한다.

같은 폴더에 있다는 이유로 같은 concurrency policy를 상정하면 안 된다.

---

## 11. Category Metadata And Roundtrip Truth

### 11.1 category truth는 폴더명이 아니라 metadata roundtrip이다

**`categories/` 디렉토리 구조는 런타임 동작의 진실 소스가 아니다.**
도구가 어느 카테고리로 보이는지는 도구 JSON의 `category`, `_category` 메타와 discovery 결과가 결정한다.
디렉토리 구조는 파일 정리를 위한 편의 수단이며, 언제든 재편될 수 있다.

category truth는 다음 조합으로 판단한다:

- 각 tool manual의 `category`, 필요 시 `_category`
- category tree metadata 파일 `category.json`
- discovery/binding/listing 코드가 반환하는 category 값
- roundtrip test 결과

예: 현재 `toolsmith.json` / `tool_manager.json` 파일은 물리적으로 `ai_os_runtime/toolsmith/core` 아래에 있지만, manual `category`는 `ai_builder/toolsmith`이고 roundtrip 테스트도 이 category로 list/tree/filter를 검증한다.

### 11.2 `category.json`의 역할

`category.json`은 단순 장식이 아니다.

- display_name, description, icon/color, order
- profile별 tool set
- tool tier 정보

하지만 이것도 모든 tool source의 owner는 아니다. 실제 개별 tool이 어느 category로 보이는지는 manual metadata와 discovery 결과가 함께 결정한다.

### 11.3 roundtrip으로 검증해야 하는 이유

다음이 성립해야 category가 맞다.

1. category list에 노출된다.
2. 해당 category로 tool list 조회가 된다.
3. processor-bound tool의 category가 다시 list_tools 필터와 roundtrip 된다.

이걸 보장하는 핵심 검증면이
`kait_os_main/tests/toolsmith/test_toolsmith_category_roundtrip.py`다.

### 11.4 실무 금지사항

- 폴더명을 바꾸면 category contract도 자동 변경된다고 가정하지 않는다.
- 반대로 폴더명을 못 바꾼다고 고정 정책으로 문서화하지도 않는다.
- category 깨짐의 1차 의심 대상은 하드코딩 문자열, suffix/equality 비교, stale test다.

---

## 12. CI Mandatory Gates

통과하지 못하면 병합 금지.

### 12.1 현재 필수 테스트

- `kait_os_main/tests/test_utcp_input_object_schema_contract.py`
- `kait_os_main/tests/test_tool_registry_contract.py`
- `kait_os_main/tests/test_utcp_icon_url_contract.py`
- `kait_os_main/tests/test_utcp_contract_governance_gates.py`
- `kait_os_main/tests/test_http_handler_provider_neutrality_contract.py`
- `kait_os_main/tests/toolsmith/test_toolsmith_category_roundtrip.py`
- `kait_os_main/tests/test_tool_executor_result_contracts.py`
- `kait_os_main/tests/toolsmith/test_toolsmith_contract.py`
- `kait_os_main/tests/toolsmith/test_toolsmith_unified.py`
- `kait_os_main/tests/toolsmith/test_toolsmith_validation_matrix.py`
- `kait_os_main/tests/toolsmith/test_toolsmith_ux_contract.py`

### 12.2 신규 강제 게이트 (구현 완료: baseline fail-closed)

- 계약 예산 린트: 필수 인자 수, 선택 인자 과다 노출, payload 과다 신호(출력 배열/페이징)
- 제네릭 출력 스키마 금지 검사
- alias 중복/신규 alias 금지 검사
- action 통합 도구 루트 과다 필드 검사
- 상태 변경 도구 병렬 안전성 검사:
  - 기본: `metadata.serial_execution=true` + `metadata.serial_execution_mode=mutating`
  - 멀티 워커/멀티 인스턴스 전역 정합이 필요한 경우 `metadata.serial_execution_scope=distributed`(기본값) 유지
  - 단일 프로세스 로컬 직렬화만 허용할 때만 `metadata.serial_execution_scope=process`
- 범용 핸들러 중립성 검사:
  - `http/http_handler.py`에서 공급자 전용 분기/하드코딩 문자열 금지
- 운영 방식: 기존 부채는 baseline으로 동결하고, 신규/증가 위반은 CI에서 즉시 차단

### 12.3 문서-코드-테스트 1:1 매핑 규칙

- 문서 주장마다 코드 SSOT와 테스트 파일을 동시에 명시한다.
- 문서만 바꾸거나 테스트만 바꾸는 단독 변경은 금지한다.
- 최소 매핑 단위는 아래 4축이다:
  - 계약 예산/스키마 규칙
  - 레지스트리/alias 거버넌스
  - strict/dry_run 반영 경계
  - 병렬/연속 호출 안정성

### 12.4 병렬/연속 호출 실패 패턴 재현 매트릭스

| 실패 패턴 | 차단 규칙 | 코드 SSOT | 재현/회귀 테스트 |
|---|---|---|---|
| 동일 키 동시 mutate 경합 | 동일 키는 직렬화, reentrant 허용 | `kait_os_main/services/tools/execution_lock.py` | `kait_os_main/tests/test_tool_execution_lock_contract.py` |
| lock 스펙 해상도 실패 | fail-closed: 예외 전파 후 실행 실패 | `kait_os_main/tools/tool_executor_parts/core/runtime/pipeline.py` | `kait_os_main/tests/test_tool_execution_lock_contract.py` |
| bind/unbind DB lock 일시 실패 | transient lock 재시도 후 수렴 | `kait_os_main/tools/handlers/ai_builder/toolsmith/binding.py` | `kait_os_main/tests/toolsmith/test_toolsmith_ux_contract.py` |
| 병렬 블록 시작/종료 이벤트 중복 | `parallel_group_start` 단일화 + complete 정합 | `kait_os_main/core/orchestration/graph/executor_mixins/parallel.py` | `kait_os_main/tests/test_graph_executor_parallel_contract.py` |
| 파이프라인 시작 이벤트 중복 송출 | 시작 이벤트 SSOT 단일화 | `kait_os_main/core/orchestration/pipeline_orchestrator_parts/execution/streaming.py` | `kait_os_main/tests/test_pipeline_start_dedup_contract.py` |
| tool_call_start 누락/순서 역전 | lifecycle 이벤트 정규화(backfill) | `kait_os_main/core/common/events_parts/core/tool_lifecycle.py` | `kait_os_main/tests/test_tool_lifecycle_stream_contract.py` |
| ephemeral passthrough에서 lifecycle 누락 | SSE passthrough 단계에서 backfill 보장 | `kait_os_main/core/common/events_parts/core/stream_passthrough.py` | `kait_os_main/tests/test_ephemeral_stream_tool_lifecycle_contract.py` |

### 12.5 Background tool task runtime contract

Long-running or detachable UTCP tool calls must use the shared background task contract instead of inventing per-tool callback/polling semantics.

- Code SSOT: `kait_os_main/core/execution/tool_background_task_contract.py`
- Design SSOT: `kait_os_main/docs/runtime/tool_background_task_runtime_contract.md`
- First adapter: shell `command_id` via `shell_background_task`
- Immediate result: compact ack only; it is not the terminal semantic result
- Terminal result: execution journal fact + non-visible `tool_result` actor wake/continuation
- Poll/status APIs: manual inspection, UI live-tail, recovery, final-output detail, and control only
- Manifest declaration: `metadata.background_task`; do not add generic background runtime fields to every public schema
- Cache rule: delivery controls such as `background`, runtime wait/poll settings, and delivery idempotency keys are excluded from the semantic result cache basis

Regression owners:

- `kait_os_main/tests/test_tool_background_task_contract.py`
- `kait_os_main/tests/test_shell_background_task_autowake_contract.py`
- `kait_os_main/tests/test_runtime_wake_facts_contract.py`
- `kait_os_main/tests/test_utcp_contract_governance_gates.py`

### 12.6 실행 예시

```bash
pytest \
  kait_os_main/tests/test_utcp_input_object_schema_contract.py \
  kait_os_main/tests/test_tool_registry_contract.py \
  kait_os_main/tests/test_utcp_icon_url_contract.py \
  kait_os_main/tests/test_utcp_contract_governance_gates.py \
  kait_os_main/tests/test_http_handler_provider_neutrality_contract.py \
  kait_os_main/tests/test_tool_execution_lock_contract.py \
  kait_os_main/tests/test_graph_executor_parallel_contract.py \
  kait_os_main/tests/test_pipeline_start_dedup_contract.py \
  kait_os_main/tests/test_tool_lifecycle_stream_contract.py \
  kait_os_main/tests/test_ephemeral_stream_tool_lifecycle_contract.py \
  kait_os_main/tests/toolsmith/test_toolsmith_contract.py \
  kait_os_main/tests/toolsmith/test_toolsmith_unified.py \
  kait_os_main/tests/toolsmith/test_toolsmith_validation_matrix.py \
  kait_os_main/tests/toolsmith/test_toolsmith_ux_contract.py
```

---

## 13. End-To-End Procedure

1. 목적 고정: 도구가 해결할 작업을 1문장으로 고정
2. 기존 카테고리/프로토콜/핸들러 스캔
3. authoring mode 선택:
   - 수동 고정형이면 manual JSON
   - 의도 기반 초안/검증 루프면 Toolsmith
4. `http/https` 우선으로 최소 계약 작성
5. provider canonical form과 alias normalization 확인
6. outputs를 업무 의미 단위로 명시(`maxItems`/limit 포함)
7. `metadata.output_type` 필요 여부 판단
8. `dry_run + strict_required=true` 검증
9. `dry_run=false` 반영 + bind + smoke_test
10. JSON 변경은 reload, Python 변경은 restart 경계 확인
11. CI gates + 실패 패턴 재현 테스트 통과 확인
12. 문서(UTCP Guide/Architecture Reference)와 코드/테스트 매핑 동기화

---

## 14. Final Checklist

- [ ] 이 문서의 복붙 템플릿 기준으로 최초 계약 작성
- [ ] 시작 전 기존 카테고리/프로토콜/핸들러 스캔 완료
- [ ] 카테고리 경로 하드코딩 스캔 완료(죽은 코드 잔재 없음)
- [ ] manual JSON vs Toolsmith authoring mode를 의식적으로 선택함
- [ ] provider canonical form/alias normalization 확인
- [ ] internal-only / unsafe provider 여부 확인
- [ ] 입력/출력/메타데이터 예산 준수
- [ ] 결과 payload의 불필요 메타데이터 제거
- [ ] `metadata.output_type`를 canonical value로 사용하거나 생략함
- [ ] `http/https` 우선 검토 완료(신규 handler 필요성 근거 확보)
- [ ] 범용 handler에 공급자 전용 분기를 추가하지 않았음(필요 시 도메인 레이어로 분리)
- [ ] canonical/alias/sunset 정책 준수
- [ ] 상태 변경 도구는 `metadata.serial_execution=true` + `serial_execution_mode=mutating` 설정
- [ ] 전역 정합이 필요하면 `serial_execution_scope=distributed` 유지(기본값), 예외적 로컬 모드만 `process`
- [ ] `toolsmith`와 `tool_manager`의 lock semantics를 같은 것으로 가정하지 않음
- [ ] category truth를 폴더명이 아니라 metadata + roundtrip으로 확인함
- [ ] `dry_run=false` 반영 시 `strict_required=true`
- [ ] JSON reload / Python restart 경계를 확인함
- [ ] CI mandatory gates 통과
- [ ] 병렬/연속 호출 실패 패턴 재현 테스트 통과
- [ ] 문서-코드-테스트 1:1 매핑 갱신
- [ ] 실행 결과가 passthrough 카테고리에 해당하면 구조화 실패 payload로 설계했음
- [ ] `env_keys`로 필수 환경변수를 명시했음

---

## 15. Reference Map

상세/도메인별 확장 내용은 아래 문서를 참조한다.

- 도메인별 AI OS 도구 맵: `kait_os_main/utcp/TOOL_PACK_MAP_AI_OS_EXCLUSIVE.md`
- Native Connector 도구 맵: `kait_os_main/utcp/TOOL_PACK_MAP_NATIVE_CONNECTORS.md`
- 도구 팩 맵 인덱스: `kait_os_main/utcp/TOOL_PACK_MAP_INDEX.md`
- 대량 생성/프로토콜 선택/아이콘 정책: `kait_os_main/utcp/UTCP_BULK_TOOL_FACTORY_PLAYBOOK.md`
- 미디어 도구 표준: `kait_os_main/utcp/UTCP_MEDIA_IMAGE_VIDEO_STANDARD_GUIDE.md`
- 시스템 아키텍처 상위 맥락: `KAIT DOCS/KAIT_OS_MAIN_ARCHITECTURE.md`
- 아키텍처 빠른 라우팅: `KAIT DOCS/KAIT_OS_MAIN_ARCHITECTURE_REFERENCE.md`

---

**한 줄 원칙**: 엔진이 어떻게 도는지 알고 나서 JSON을 써라. 그러면 다시 고치지 않는다.
