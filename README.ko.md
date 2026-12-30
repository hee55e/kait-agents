![KAIT OS](docs/brand/kait.png)

# KAIT OS

**그래프로 AI를 만들고 내 PC에서 실행하세요.** Studio에서 모델과 도구를 연결하고, 대화 화면에서 바뀐 동작을 확인하세요.

[English](README.md) · [Engine](kait_os_main/) · [Studio](kait_studio/src/) · [Desktop](kait_desktop/src/) · [Grok integration](kait_os_main/core/llm_direct/providers/grok/) · [License](LICENSE)

**Windows 소스판** · 첫 그래프는 API 키 없이 Mock으로 시험할 수 있습니다.

## Windows에서 시작하기

Python 3.11 이상과 Node.js 22, npm을 설치하세요. 다른 KAIT가 동작하지 않는 환경에서 Git으로 내려받고 시작 스크립트를 검토하세요. 이미 내려받았다면 저장소 루트에서 마지막 줄만 실행하세요. 첫 실행은 인터넷으로 의존성을 내려받습니다.

```powershell
git clone https://github.com/hee55e/kait-community.git
cd kait-community
.\Start-KAIT.cmd -LocalOnly -DisableMobilePublic -NoHotReload
```

브라우저만 사용하려면 `-NoDesktop`을 덧붙이세요. Studio는 `http://127.0.0.1:3001`, 엔진 상태는 `http://127.0.0.1:17801/health`에서 확인합니다. 같은 포트를 쓰는 다른 설치본과 동시에 실행하지 마세요.

## 첫 대화

로컬 계정을 만들고 Studio에서 새 AI에 LLM 프로세서를 추가하세요. 제공자를 mock, 모델을 `mock-model`로 설정하고 그래프를 저장한 뒤 메시지를 보내세요. `Mock response from mock-model`은 그래프 실행 경로를 확인하는 고정 응답입니다. 실제 추론은 별도 모델 연결이 필요하며 비용이 발생할 수 있습니다.

개인 설정과 키는 저장소에 올리지 마세요. 서버를 외부로 열지 말고 에이전트에 필요한 도구만 연결하세요. 내부 테스트·작업 기록과 선택형 드라이버의 사전 빌드 파일은 제외했습니다. 수정과 빌드, 라이선스 정보는 [영문 안내](README.md)를 참고하세요.

## 소스판 범위

Windows 로컬 실행용입니다. Electron 앱과 프로필 연동 소스를 포함하며 별도 네이티브 설치 프로그램, 서명 패키지 제작과 모바일 외부 접속 서비스는 제공하지 않습니다. 외부 로고 대신 자체 커넥터 아이콘을 사용합니다. DeepSeek 전용 토큰 표를 제외해 토큰 수가 추정치로 표시될 수 있습니다. 사전 빌드한 Browser-Use·CUA 드라이버, 개인 전용 설정 및 외부 스킬 묶음은 포함하지 않습니다.
