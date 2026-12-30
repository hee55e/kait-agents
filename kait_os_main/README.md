# KAIT OS Backend

> **Knowledge → Architect → Intelligence → Technology**

KAIT OS의 핵심 백엔드 엔진입니다. AI 그래프 오케스트레이션, 도구 실행, 다중 모달 처리를 담당합니다.

---

## 📁 주요 디렉토리 구조

| 디렉토리 | 역할 |
|---------|------|
| **core/** | 핵심 시스템 - 그래프 실행, 컨텍스트 필터, 샌드박스, UCF |
| **routers/** | FastAPI 라우터 (REST API 엔드포인트) |
| **services/** | 비즈니스 로직 서비스 레이어 |
| **tools/** | UTCP 도구 실행 시스템 및 핸들러 |
| **db_models/** | SQLAlchemy ORM 모델 |
| **platforms/** | Client/Cloud 플랫폼별 구현 |
| **connectors/** | 외부 서비스 연동 (MCP, OAuth 등) |
| **utcp/** | Universal Tool Calling Protocol 매뉴얼 |

---

## 🚀 실행 방법

### 개발 환경 (Client Local)

```bash
# 권장: 통합 엔트리포인트
python -m kait_os_main.run --profile client_local --port 17801

# (고급) 직접 실행
python -m kait_os_main.platforms.client.main --port 17801
```

추가 옵션:
- `--status`: 실행 상태 확인
- `--stop`: 실행 중인 엔진 종료
- `--restart`: 실행 중이면 재시작

### 환경 설정

1. `.env.example`을 `.env`로 복사
2. 필수 환경변수 설정:
   - `DATABASE_URL` 또는 `DB_*` 설정
   - `SECRET_KEY` (JWT 서명용)
   - LLM API 키 (OPENAI_API_KEY, GOOGLE_API_KEY, ANTHROPIC_API_KEY 중 하나)

### Agent CLI 프론트엔드

백엔드 API에 직접 연결되는 CLI 프론트엔드입니다.

```bash
# 기본 실행
python -m kait_os_main.cli --base-url http://localhost:17801 --token <JWT>

# 이메일/비밀번호 로그인
python -m kait_os_main.cli --email user@example.com --password <PASSWORD>

# 인증 없이 먼저 열고, CLI 내부에서 /login 실행
python -m kait_os_main.cli

# 백엔드 로그인 페이지 URL 직접 지정(선택)
python -m kait_os_main.cli --login-url http://localhost:17801/api/v1/auth/login

# 단일 요청 후 종료
python -m kait_os_main.cli --token <JWT> --message "현재 상태 요약해줘"
```

주요 명령:
- `/help`
- `/login` (브라우저 자동 오픈 → 인증 완료 시 CLI에 자동 적용)
- `/ai list`
- `/ai use <id|index|name>`
- `/session new`
- `/raw on`
- `/exit`

---

## 📜 라이선스

이 프로젝트는 **Apache License 2.0**으로 배포됩니다.
자세한 내용은 루트의 `LICENSE`와 `NOTICE`를 참조하세요.

---

## 🏗️ 아키텍처 개요

```
Layer 5: Direct Providers (LLM, Embedding, TTS, STT)
Layer 4: Sessions (Personal, World)
Layer 3: AI Instance (Graph + Runtime)
Layer 2: Graph Orchestration (GraphExecutor)
Layer 1: Execution Units (ProcessorTypes)
Layer 0: Foundation (UCF, UTCP, Segment)
Layer 외부(Optional Domain): Binding AI (/api/v1/binding/*, fill 중심)
```

자세한 내용: [`KAIT DOCS/KAIT_OS_MAIN_ARCHITECTURE.md`](../KAIT%20DOCS/KAIT_OS_MAIN_ARCHITECTURE.md), [`KAIT DOCS/KAIT_OS_MAIN_SEQUENCE_DIAGRAM.md`](../KAIT%20DOCS/KAIT_OS_MAIN_SEQUENCE_DIAGRAM.md), [`docs/`](../docs/) 참조

---

## 🧪 테스트

```bash
# 프로젝트 루트에서
python workbench/run_all_tests.py
```

---

## 🧱 클라이언트 빌드 (Engine 패키징)

클라이언트 빌드는 `platforms/client`의 프로필이 동적 모듈/리소스를 자동 스캔합니다.
프로필 설정: `kait_os_main/platforms/client/client_profile.json`

### 1) (선택) 프론트엔드 준비

`kait_studio/dist`가 있으면 클라이언트에 포함됩니다.

### 2) (선택) 프로필 점검

```bash
python -m kait_os_main.platforms.client.build_profile \
  --config kait_os_main/platforms/client/client_profile.json
```

### 3) PyInstaller (권장 기본)

```bash
pyinstaller kait_os_main/platforms/client/kait_engine.spec
```

출력: `dist/kait_engine(.exe)`

### 4) Nuitka (고성능 컴파일 전략)

```bash
python -m kait_os_main.platforms.client.build_nuitka \
  --config kait_os_main/platforms/client/client_profile.json
```

실행 빌드:

```bash
python -m kait_os_main.platforms.client.build_nuitka \
  --config kait_os_main/platforms/client/client_profile.json \
  --execute
```

