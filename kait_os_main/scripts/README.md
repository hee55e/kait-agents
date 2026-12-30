> **Overview**: `kait_os_main/scripts`는 정규 테스트 파이프라인 밖의 임시 개발 검증 스크립트를 위한 디렉토리.

## Mechanism
### Inventory
- 유지 중인 실행 스크립트: `7`

### Components
- `trigger_delivery_repro.py`
  - 목적: `5분 스케줄 트리거 + 다른 AI 동시 스트리밍` 운영 시나리오 재현
  - 관측: `state-events(session_updated)` + `scheduler/status` + `conversation/sessions`
  - 판정: `drop_rate`, `failed delivery`, `pending terminal`, `missing fire estimate`, `load SSE latency p95/p99`, `baseline 대비 latency regression`
- `validate_architecture_docs_contract.py`
  - 목적: 아키텍처 문서-코드 소유 경계 무결성 검증
  - 관측: canonical 문서 존재, 상세 문서 존재, 소유 경로 존재, 경로 중복 소유
  - 판정: 문서 계약 위반 항목 0건
- `validate_provider_contract.py`
  - 목적: Provider 타입 계약(메타데이터/핸들러 매니페스트/JSONB 스키마) 정합 검증
  - 관측: static provider 허용 집합, handler manifest provider 허용 집합, unknown provider 거부 여부
  - 판정: provider 계약 위반 항목 0건
- `validate_backend_quality_gate.py`
  - 목적: 백엔드 변경 시 루트원인/SRP/SSOT 유지보수성 품질 게이트 강제
  - 관측: 변경 Python 파일의 신규 `Any`, 신규 `deepcopy`, 신규 로컬 절대경로, 라인 증가에 따른 SRP review trigger
  - 판정: 신규 타입 구멍/무지성 deepcopy/하드코딩 경로 0건, 500/1000라인 초과 증가는 숫자 맞추기가 아니라 구조 분리 또는 reasoned SRP review 필요
- `migrate_graph_edges_only_contract.py`
  - 목적: 레거시 graph routing 필드(`next_node_id`/`edge`/`paths`)를 canonical `edges[]` 계약으로 정규화
  - 관측: 엔티티별 변경 여부, disallowed contract 이슈, validator 회귀 여부
  - 판정: disallowed_after 0, validator regression 0
- `analyze_assistant_upsert_perf.py`
  - 목적: Assistant upsert 경로의 성능 병목 분석
  - 관측: 단계별 수행시간, 누적 시간, 병목 구간
  - 판정: 병목 후보와 개선 우선순위 리포트
- `grant_admin_account.py`
  - 목적: 계정 식별자+비밀번호 검증 후 `users.is_admin=true` 승격
  - 관측: 식별자 조회 결과, 비밀번호 검증 결과, 최종 admin 상태
  - 판정: 인증 성공 계정만 admin 승격 (dry-run 지원)

### Usage
```bash
python kait_os_main/scripts/trigger_delivery_repro.py \
  --base-url http://localhost:8000 \
  --token "$KAIT_TOKEN" \
  --schedule-ai-id <SCHEDULE_AI_ID> \
  --load-ai-id <LOAD_AI_ID> \
  --trigger-id <TRIGGER_ID> \
  --duration-minutes 30 \
  --schedule-interval-seconds 300 \
  --load-workers 2 \
  --load-interval-seconds 8 \
  --report-json /tmp/trigger_delivery_repro.json

python kait_os_main/scripts/trigger_delivery_repro.py \
  --base-url https://<STAGING_HOST> \
  --token "$KAIT_TOKEN" \
  --schedule-ai-id <SCHEDULE_AI_ID> \
  --load-ai-id <LOAD_AI_ID> \
  --trigger-id <TRIGGER_ID> \
  --duration-minutes 30 \
  --load-workers 2 \
  --load-interval-seconds 8 \
  --min-load-latency-samples 30 \
  --max-load-stream-terminal-p95-ms 1800 \
  --max-load-stream-terminal-p99-ms 2600 \
  --max-load-stream-first-event-p95-ms 600 \
  --baseline-report-json /tmp/trigger_delivery_repro_baseline.json \
  --max-load-stream-terminal-p95-regression-ratio 1.0 \
  --max-load-stream-terminal-p99-regression-ratio 1.0 \
  --max-load-stream-first-event-p95-regression-ratio 1.0 \
  --load-latency-regression-absolute-ms 0 \
  --report-json /tmp/trigger_delivery_repro_staging.json

python kait_os_main/scripts/validate_architecture_docs_contract.py
python kait_os_main/scripts/validate_provider_contract.py
python kait_os_main/scripts/validate_backend_quality_gate.py
python kait_os_main/scripts/grant_admin_account.py
python kait_os_main/scripts/grant_admin_account.py --identifier user@example.com --by email
```

필요 시 트리거를 강제로 interval(300s)로 맞추려면 `--upsert-trigger` 옵션을 사용한다.

CI 자동 실행은 `.github/workflows/kait_staging_sse_gate.yml`에서 제공한다.
- 필수 시크릿: `KAIT_STAGING_BASE_URL`, `KAIT_STAGING_TOKEN`, `KAIT_STAGING_SCHEDULE_AI_ID`, `KAIT_STAGING_LOAD_AI_ID`, `KAIT_STAGING_TRIGGER_ID`
- 선택 시크릿: `KAIT_STAGING_BASELINE_REPORT_JSON` (baseline regression gate 활성화)

GitHub 외 스케줄러에서도 동일하게 `trigger_delivery_repro.py`를 실행할 수 있도록, 주요 게이트 파라미터는 `KAIT_STAGING_*` 환경변수로 주입 가능하다.
- 예: `KAIT_STAGING_DURATION_MINUTES`, `KAIT_STAGING_LOAD_WORKERS`, `KAIT_STAGING_MAX_LOAD_STREAM_TERMINAL_P95_MS`, `KAIT_STAGING_MAX_LOAD_STREAM_TERMINAL_P99_MS`, `KAIT_STAGING_REPORT_JSON`

## Windows / Local Scaling Benchmark Contract

Windows native에서는 `WORKERS`/`WEB_CONCURRENCY`로 Uvicorn 서버 프로세스를 늘리지 않는다. 서버는 `WORKERS=1`로 유지하고, 실행 병렬성은 `KAIT_EXECUTION_BACKEND=arq` + `Start-KAIT.ps1 -GraphWorkerCount N -GraphWorkerMaxJobs M` / `-MemoryWorkerCount N -MemoryWorkerMaxJobs M`로 확장한다.

권장 절차:
1. baseline: `Start-KAIT.ps1 -GraphWorkerCount 1 -GraphWorkerMaxJobs 20`로 기동 후 `trigger_delivery_repro.py --report-json baseline.json` 실행
2. scaled/default: `Start-KAIT.ps1 -GraphWorkerCount 2 -GraphWorkerMaxJobs 10` 또는 작업 특성에 맞게 max_jobs 조정 후 같은 스크립트 실행
3. gate: `--baseline-report-json baseline.json` + p95/p99 regression ratio를 사용해 성능 회귀를 차단
4. 운영 receipt: `build_warning_trace_receipt.py`로 `arq_queue_wait` / `arq.worker.capacity` trace를 포함한 병목 receipt 생성

`arq_queue_wait`는 named performance budget으로 등록되어 queue ready time부터 worker start까지를 관측한다. 이 값이 줄지 않으면 worker 수/`max_jobs` 증가가 실제 병목을 해결하지 못한 것이다.

## Evolution Protocol
- 스크립트는 "개발 검증" 목적만 유지.
- 시스템 런타임 엔트리(`app.py`, worker)와 책임 분리 유지.
- 새 스크립트 추가 시 문서와 실제 파일 목록을 동시에 갱신.
