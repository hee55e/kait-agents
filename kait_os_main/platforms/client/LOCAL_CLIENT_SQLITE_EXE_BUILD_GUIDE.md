# 로컬 클라이언트(SQLite) EXE 빌드 가이드

이 문서는 `client_local` 프로필(SQLite) 기준으로 Windows에서 EXE를 안정적으로 빌드하는 절차를 정리합니다.

## 0) 현재 상태 (2026-04-12 기준)

현재 기준으로 **build preflight는 통과합니다**.

확인된 최신 결과:
- profile: `client_local (balanced)`
- `checked_modules`: 226
- `module_import_failures`: 0
- `registry_failures`: 0
- report: `build/client_preflight_report.json`

추가로 2026-04-12에 아래 구조 개선이 반영되었습니다.
- preflight가 `additional_handlers`를 올바르게 기대치에 포함
- preflight import 검증 시 `KAIT_DISABLE_STARTUP_PREFETCH=true`를 주입하여 false-negative import deadlock 제거
- packaged callable app 경로에서 Uvicorn single-worker 계약 강제
- `startup/router_specs.py`의 router dynamic-import surface를 build profile에 자동 포함
- `_EXPORT_MAP` 기반 lazy facade package submodule chain을 build profile에 자동 포함
- packaged client에서 SQLite `DATABASE_URL` 설정 후 DB runtime globals 재바인딩

즉, 예전처럼 "preflight 자체가 깨져서 빌드 못 한다" 단계는 지났고,
이제는 **실제 EXE smoke/배포 품질 검증 단계**로 넘어온 상태입니다.

## 1) 완료 판정 기준

아래 4개를 모두 만족하면 “빌드/데모 준비 완료”입니다.

- `build_preflight`가 `OK`로 종료됨(실패 0)
- `client_profile.json`이 `mode: balanced`로 유지됨
- Windows 전용 가상환경(`.venv_win`)에서 설치/검증/빌드를 일관되게 수행함
- 생성된 EXE가 `/health`에서 `startup.ok=true`와 `database_schema_bootstrap.ok=true`를 반환함

빌드 재현과 외부 공개 판정은 별개다. `build_profile --emit`이 생성하는 `build_profile.resolved.json`은 빌드 머신 경로가 있는 **사설 진단**이다. PyInstaller와 Nuitka에 넣는 `client_profile.resolved.json`은 `bundled_imports.py`가 읽는 `module_imports`만 포함한다. 런처 자산은 엔진이 아니라 별도 런처가 소유한다. 최종 엔진 안에서 런타임 프로필 및 렌더러 파일을 재검수한다. 빌드 전 검사나 모듈 개수 일치만으로는 출하할 수 없다.

두 엔진 포장기는 `packaging_data()`에서 기존 Studio dist를 읽기 전용으로 취급하고, 임시 폴더에 별도 사본을 만들어 포장한다. `studio_assets.sha256`은 내부 호환용 정적 입력 고정표다. 텍스트는 CRLF를 LF로 바꾼 지문을 비교하고 바이너리는 원본 바이트를 대조한다. 모델·번역 런타임과 LPC 이미지·출처 고지는 별도 공급이 필요하다. 누락 또는 변경 시 원본 및 용도를 검수한 뒤 개별 지문을 갱신한다. 현재 폴더 전체를 자동 승인하지 않는다. 개발용 이미지·디자인 비교 페이지·소스맵은 엔진 사본에서 제외한다. 세 진입 HTML과 컴파일 결과는 별도 규칙으로 선별하므로 **최종 코드와 내장 미디어에 대한 공개 검수는 여전히 필요하다**. 진단용 `build_profile --emit` 출력과 Nuitka 명령 미리보기는 실제 포장 결과가 아니다.

`client_local` 엔진은 `client_runtime.sha256`의 고정 자원(광장 동반 스킬 `skills/kait-commons/SKILL.md` 포함)과 실행 레지스트리 JSON을 따로 검사한다. 스킬의 Python 파일은 모듈이 아닌 열람·실행용 자원이다. 작업자용 스킬·평가 자료·설치 기록·테스트 범주를 통째로 복사하지 않는다. 도구 예시·설명의 식별자와 로컬 경로는 포장용 사본에서만 합성 값으로 바꾼다.

레지스트리 변경 시 **고정한 소스**에서 누락·추가·수정 파일과 실제 로더의 등록 결과를 먼저 비교한다. `_CLIENT_REGISTRY_SHA256`은 투영 후 각 파일의 `SHA256  패키지상대경로`(두 칸, `/`, LF)를 경로 순으로 정렬한 UTF-8 목록의 SHA-256이다. 미검수 파일을 포함하려고 오류에 표시된 값을 그대로 옮기지 않는다. 완성품에서는 파일 외에 컴파일된 설명 문자열과 숨김 임포트까지 확인한다.

## 2) SQLite 로컬 프로필 동작 원칙

`client_local` EXE는 실행 시 `DATABASE_URL`이 비어 있으면 자동으로 SQLite를 사용합니다.

- 기본 DB URL: `sqlite+aiosqlite:///{KAIT_DATA_DIR_or_LOCALAPPDATA}/db/kait.db`
- 기본 데이터 루트(Windows): `%LOCALAPPDATA%\KAIT`
- `KAIT_DATA_DIR`를 지정하면 해당 경로를 우선 사용

## 3) 권장 작업 순서 (PowerShell)

프로젝트 루트: `D:\workspace\kait`

### 3-1. Windows 전용 venv 생성

```powershell
cd D:\workspace\kait
py -3.12 -m venv .venv_win
.\.venv_win\Scripts\Activate.ps1
python -m pip install -U pip setuptools wheel
```

### 3-2. 통합 의존성 설치 (무버전)

```powershell
python -m pip install -r kait_os_main\requirements-all-unpinned.txt
python -m pip install -r kait_os_main\requirements-browser-use-pinned.txt
python -m pip check
```

참고 파일:
- `kait_os_main/requirements-all-unpinned.txt`
- `kait_os_main/requirements-browser-use-pinned.txt`
- `kait_os_main/REQUIREMENTS_ALL_UNPINNED_GUIDE.md`

두 번째 명령은 Browser-Use 전용 curated direct dependency와 committed KAIT wheel을 함께 설치하고,
core의 `google-genai` 지원 경계와 wheel metadata가 충돌하지 않는지 resolver와 `pip check`로 검증합니다.

### 3-2-1. 빌드 도구 설치

`requirements-all-unpinned.txt`에는 빌드 도구(PyInstaller/Nuitka)가 포함되지 않을 수 있으므로 명시적으로 설치합니다.

```powershell
python -m pip install -U pyinstaller nuitka
```

참고:
- PyInstaller는 공식 문서 기준 `python -m PyInstaller` 형태도 지원하며, module name은 case-sensitive 입니다.
- Nuitka는 Windows에서 실제 빌드 시 C 컴파일러 요구사항을 먼저 충족해야 합니다.

### 3-2-2. 오프라인 토큰 사전 준비 (`client_local`)

사전과 고지는 개발 캐시 전체가 아니라 검수된 빌드 입력이다. `tokenizer_assets.py`의 `BPE_FILES`가 지정한 두 파일명과 SHA-256을 갖춘 별도 폴더를 준비한다. `cl100k_base`와 `o200k_base`의 내용 지문은 설치한 `tiktoken_ext.openai_public`의 `expected_hash`로 대조한다. 현재 검증한 배포본은 `tiktoken` 0.13.0이다. 공급 모듈과 라이선스가 바뀌면 해당 배포본과 지문을 별도로 검토한다. 사전의 재배포 권리도 별도 확인 대상이다.

다음은 격리된 빌드 셸에서만 지정한다. 빌드용 사전 경로를 사용자 환경이나 실행 프로필에 기록하지 않는다.

```powershell
$env:TIKTOKEN_CACHE_DIR = (Resolve-Path -LiteralPath '.\reviewed-vocabulary').Path
```

누락·링크·변조는 실패로 처리한다. 사전 검증은 모듈 검사보다 앞서므로 보고서가 아직 생성되지 않았을 수 있다. 이전 빌드의 보고서를 재사용하지 않는다. 최종 검증은 호스트 사전 없이 두 인코딩의 실제 이름과 다국어 표본 계산값을 대조한다. 문자 수를 4로 나눈 대체값은 성공이 아니다.

패키지 진입 시 사전 로드에 실패하면 `CLIENT_TOKENIZER_INVALID`와 종료 코드 `78`을 확인한다. 파일 로그를 켰고 실행 폴더에 쓸 수 있을 때는 `KAIT.log`에도 남는다. 사용자 DB·키를 지우거나 캐시를 임의로 채우지 말고 검증된 설치본으로 복구한다. 이 검사는 두 기본 인코딩에 한정되며 다른 모델·서비스의 오프라인 실행을 보증하지 않는다.

### 3-3. preflight 실행 (반드시 통과)

```powershell
python -m kait_os_main.platforms.client.build_preflight --config kait_os_main/platforms/client/client_profile.json --mode balanced --report build/client_preflight_report.json
```

- 실패 시 최초 오류와 이번 실행에서 생성된 `build/client_preflight_report.json`의 `module_import_failures`, `registry_failures`를 확인
- 이 단계 실패 상태에서는 EXE 빌드를 진행하지 않음

### 3-4. 빌드 (권장 경로 우선)

**현재 권장: PyInstaller**

```powershell
python -m PyInstaller kait_os_main/platforms/client/kait_engine.spec --noconfirm --clean
```

보조 경로(Nuitka helper):

```powershell
python -m kait_os_main.platforms.client.build_nuitka --mode balanced --execute
```

주의:
- 두 빌드 경로 모두 preflight를 먼저 수행하며, 실패 시 즉시 중단됩니다.
- 2026-04-12 기준 로컬 repo에서는 PyInstaller spec 경로가 더 성숙합니다.
- Nuitka helper는 `extra_hiddenimports`와 Nuitka 전용 `nuitka_include_packages` / `nuitka_include_package_data` / `nuitka_nofollow_imports` 정책을 사용합니다. PyInstaller용 `extra_submodule_packages` / `collect_all_packages`는 기본적으로 Nuitka `--include-package`로 변환하지 않습니다. 거대 optional dependency graph 분석으로 빌드가 소스 분석 단계에서 장시간 정체되는 것을 막기 위한 경계입니다.

### 3-5. 실행 확인

출시 검수는 승인된 별도 Windows 환경에서 새 사용자 데이터·빈 캐시·전용 루프백 포트로 진행한다. 개발 중인 서버나 기존 프로필로 대체하지 않는다.
- `/build-info`의 빌드 식별자와 `/health`의 `startup.ok`, `startup.checks.database_schema_bootstrap.ok`가 예상과 일치하는지 확인한다. HTTP 성공만으로 판정하지 않는다.
- 격리한 `KAIT_DATA_DIR` 아래 SQLite 파일과 실제 첫 저장·재개를 확인한다. 검사용 `KAIT_ENABLE_PACKAGED_DEEP_SMOKE`를 켠 경우 읽기 전용 심층 검사도 확인한다. 이 검사는 서명된 설치·업데이트·복구의 대체물이 아니다.

## 4) 반복 수정 루프 (실패 시)

아래 루프를 고정하세요.

1. 오류 확인: `build/client_preflight_report.json`
2. 수정: 누락 패키지 설치 또는 import/registry 코드 수정
3. 재검증: `build_preflight` 재실행
4. 통과 후 빌드

## 5) 최종 고정(Freeze)

preflight 통과 + 빌드 성공 후 최종 freeze:

```powershell
python -m pip freeze > build\requirements.freeze.winvenv.txt
```

이 파일을 배포 기준 잠금 파일로 관리합니다.

## 6) 자주 발생하는 실수

- `.venv`(WSL/Linux)와 `.venv_win`(Windows) 혼용
- preflight 실패 상태에서 바로 빌드 시도
- `full` 모드로 과포함 빌드 진행
- 빌드 성공 후 freeze를 생략하여 재현성 상실
