![KAIT OS](docs/brand/kait.png)

# KAIT OS

**나만의 AI 팀을 만들고, 내 컴퓨터에서 운영하세요.**

Studio에서 팀원마다 모델과 도구를 정하고, 누가 누구에게 일을 맡길지 설계하세요. 로컬에서 실행하는 건 KAIT입니다. 연결한 외부 모델로는 데이터가 전송될 수 있습니다.

[English](README.md) · [왜 KAIT인가](#왜-kait인가) · [설치](#windows에서-시작하기) · [첫 대화](#첫-대화) · [실제 모델 연결](#실제-모델-연결) · [코드 지도](#코드-지도) · [Grok](kait_os_main/core/llm_direct/providers/grok/) · [Apache 2.0](LICENSE)

![Studio에서 Atlas에 프로세서를 추가하고 그래프를 저장한 뒤 응답을 받는 과정](docs/demo.gif)

*15초 · 실제 Studio 화면을 편집한 GIF입니다. 첫 에이전트 하나로 실행 경로를 확인합니다. Mock 응답에는 API 키가 필요 없습니다.*

## 왜 KAIT인가

LangGraph·CrewAI 같은 에이전트 프레임워크는 라이브러리입니다. 프롬프트와 도구를 잇는 코드를 직접 쓰고 배포·운영해야 합니다. KAIT는 같은 아이디어를 눈으로 보고 고칠 수 있는 그래프로 실행하는 로컬 애플리케이션입니다. 에이전트는 모델·도구·컨텍스트 필터·스킬·재귀·컴팩션 프로세서로 이루어진 그래프이며, 글루 코드 대신 Studio에서 조립합니다. 에이전트끼리 동료로 일을 위임할 수 있고(AI Network), 실행·승인·위임 임차는 내구성이 있어 재시작해도 진행 중인 인계가 조용히 사라지지 않습니다. 기본 데이터베이스는 SQLite이며 내 컴퓨터에서 실행되고, 제공자는 매니페스트로 꽂혀 같은 그래프에 외부 모델, 로컬 OpenAI 호환 서버, 오프라인 mock을 모두 쓸 수 있습니다.

## Windows에서 시작하기

**OS 지원:** Windows가 검증 대상입니다(런처·Desktop 앱). 엔진과 Studio는 Linux에서 소스로도 실행되며, 격리 게스트에서 계정 생성·mock LLM 노드·대화 왕복까지 확인했습니다. macOS는 아직 미검증이며 기여를 환영합니다([CONTRIBUTING.md](CONTRIBUTING.md)).

Python 3.11 이상과 Node.js 22, npm을 설치하세요. 다른 KAIT가 동작하지 않는 환경에서 시작 스크립트를 검토하세요. 준비는 두 단계입니다.

1. 저장소를 받습니다: `git clone https://github.com/hee55e/kait-agents.git` (또는 ZIP을 내려받아 압축을 풉니다).
2. 탐색기에서 `kait-agents` 폴더를 열고 **`Start-KAIT.cmd`를 더블클릭**합니다.

시작은 이것으로 끝입니다. 인자 없이 실행하면 새 체크아웃에서는 로컬 모드(SQLite, `.kait-runtime/local-data`, 데이터베이스 서버 불필요)가 자동 선택되고, 모바일 공개 접속은 꺼진 채로 엔진과 Studio를 기다린 뒤 KAIT Desktop 창을 엽니다. 첫 실행은 `.venv`, `kait_studio/node_modules`, `kait_desktop/node_modules`에 의존성을 내려받으므로 인터넷이 필요하고 몇 분 걸립니다. 별도 KAIT 계정은 필요 없습니다.

`Start-KAIT.cmd`를 다시 실행하면 이 폴더가 띄운 프로세스를 재시작합니다(기존 실행을 유지하려면 `-ReuseRunning`). 이 체크아웃이 띄운 것을 모두 멈추려면 폴더에서 PowerShell을 열고 `\Stop-KAIT.ps1`을 실행하세요. Studio는 `http://127.0.0.1:3001`, 엔진 상태는 `http://127.0.0.1:17801/health`에서 확인합니다. 같은 포트를 쓰는 다른 설치본과 동시에 실행하지 마세요.

선택 플래그는 터미널에서 `Start-KAIT.cmd` 뒤에 붙이거나 바로가기 대상 끝에 붙입니다.

| 플래그 | 효과 |
| --- | --- |
| `-NoDesktop` | Desktop 창을 띄우지 않음; Studio는 브라우저에서 `http://127.0.0.1:3001` 직접 열기 |
| `-NoHotReload` | 핫리로드 끄기(Development 프로필 기본 켜짐) |
| `-LocalOnly` | 로컬 모드 강제(DB가 없으면 이미 자동 선택) |
| `-DisableMobilePublic` | 모바일 공개 접속 강제 끄기(기본 꺼짐) |
| `-IncludeDevDependencies` | 개발 도구(pytest, black, mypy, mkdocs)까지 `kait_os_main/requirements-dev.txt`에서 설치. 첫 실행을 빠르게 유지하려고 기본은 꺼짐 |
| `-BackendPort 17821 -FrontendPort 3021` | 17801 또는 3001이 사용 중일 때 다른 포트 사용 |

바탕화면 바로가기는 `Start-KAIT.cmd`를 오른쪽 클릭해 **보내기 → 바탕 화면(바로 가기 만들기)**를 고르면 됩니다. 더블클릭과 똑같이 시작합니다.

## 첫 대화

로컬 계정을 만들고 Studio에서 새 AI에 LLM 프로세서를 추가하세요. 제공자를 mock, 모델을 `mock-model`로 설정하고 그래프를 저장한 뒤 메시지를 보내세요. `Mock response from mock-model`은 그래프 실행 경로를 확인하는 고정 응답입니다. 실제 추론은 별도 모델 연결이 필요하며 비용이 발생할 수 있습니다.

개인 설정과 키는 저장소에 올리지 마세요. 서버를 외부로 열지 말고 에이전트에 필요한 도구만 연결하세요. 내부 테스트·작업 기록과 선택형 드라이버의 사전 빌드 파일은 제외했습니다. 수정과 빌드, 라이선스 정보는 [영문 안내](README.md)를 참고하세요.

## 실제 모델 연결

1. 위처럼 KAIT를 시작하고 Studio(`http://127.0.0.1:3001`)를 엽니다.
2. 헤더의 아바타를 눌러 **설정 → 공급자**를 엽니다.
3. 원하는 제공자의 계정(OAuth 로그인)을 연결하거나 API 키를 붙여 넣습니다. 목록은 `kait_os_main/core/llm_direct/providers/`의 제공자 매니페스트에서 옵니다.
4. AI를 만들고 LLM 프로세서에서 제공자와 모델을 고른 뒤 그래프를 저장하고 메시지를 보냅니다.

| 제공자 | 연결 방법 |
| --- | --- |
| OpenAI | ChatGPT 로그인(기기 코드), OAuth, 또는 API 키(`OPENAI_API_KEY`) |
| Anthropic (Claude) | OAuth 계정 또는 API 키(`ANTHROPIC_API_KEY`) |
| Google (Gemini) | OAuth 계정 또는 API 키(`GOOGLE_API_KEY`) |
| xAI Grok | OAuth 계정 또는 API 키(`XAI_API_KEY`) |
| DeepSeek | API 키(`DEEPSEEK_API_KEY`) |
| Moonshot AI Kimi | API 키(`MOONSHOT_API_KEY`) |
| KAIT Provider | OAuth 계정 또는 API 키(`KAIT_API_KEY`) |
| Custom (OpenAI 호환) | 기본 URL과 모델; Ollama(`http://localhost:11434/v1`), LM Studio(`http://localhost:1234/v1`), vLLM(`http://localhost:8000/v1`) 같은 로컬 서버는 키가 필요 없습니다 |
| Mock | 인증 없음; `mock-model`은 그래프 왕복만 확인합니다 |

인증 정보는 내 컴퓨터에만 저장되며 커밋하지 않습니다. 같은 패널의 고급 설정에서 환경 변수를 직접 쓰는 방법도 남아 있습니다. 선택 목록에서 숨겨진 내장 전송 어댑터는 여기에 적지 않았습니다.

## 팀으로 확장하기

“이번 릴리스를 소개해 줘.” 한 에이전트에게 모든 권한을 주는 대신, 아래처럼 역할을 나눌 수 있습니다.

![릴리스 팀 설계 예시: 조사, 집필, 검토를 맡기고 초안을 취합](docs/brand/team.png)

**설계 예시** · Atlas가 변경 기록을 바탕으로 조사 담당에게 근거 링크를, 작성 담당에게 초안을, 검토 담당에게 주의점을 요청합니다. Atlas가 결과를 모으고 공개 여부는 사람이 결정합니다. 이 팀은 기본 설치에 포함되지 않습니다.

실제 팀을 구성하려면 역할별 AI를 만들고 필요한 도구만 허용하세요. 조율 담당에게 [AI Network](kait_os_main/utcp/categories/ai_os_runtime/agent/ai_network.json)를 연결하면 동료 탐색(`lookup`), 업무 위임(`delegate`), 결과 회수(`fetch_result`)를 사용할 수 있습니다. 실제 모델은 별도 설정이 필요합니다.

## 코드 지도

| 구성 | 역할 |
| --- | --- |
| [Engine](kait_os_main/) | 그래프 실행과 에이전트 간 작업 전달 |
| [Studio](kait_studio/src/) | 에이전트 편집과 대화 |
| [Desktop](kait_desktop/src/) | Electron 창에서 Studio 실행 |
| [Browser extension](kait_browser_extension/) | 브라우저와 KAIT 연결 |
| [CLI](kait_cli/) | 터미널 명령 |
| [SDK](kait_sdk/) | Python 모델과 요청 구성 |
| [Rust tools](kait_rust_tools/) | 네이티브 도구 소스 |
| [Plugins](kait_plugins/) | ContextOps 플러그인 |

## 소스판 범위

Windows 로컬 실행용입니다. Electron 앱과 프로필 연동 소스를 포함하며 별도 네이티브 설치 프로그램, 서명 패키지 제작과 모바일 외부 접속 서비스는 제공하지 않습니다. 외부 로고 대신 자체 커넥터 아이콘을 사용합니다. DeepSeek 전용 토큰 표를 제외해 토큰 수가 추정치로 표시될 수 있습니다. 사전 빌드한 Browser-Use·CUA 드라이버, 개인 전용 설정 및 외부 스킬 묶음은 포함하지 않습니다.
