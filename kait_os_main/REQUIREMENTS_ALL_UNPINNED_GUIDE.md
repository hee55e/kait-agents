# KAIT 통합 무버전 의존성 가이드

이 문서는 `requirements-all-unpinned.txt` 기준으로,
현재 환경을 초기화하고 전체 패키지를 최신으로 다시 설치한 뒤,
최종 freeze까지 마무리하는 절차입니다.

## 1) 파일 위치

- 통합 파일: `kait_os_main/requirements-all-unpinned.txt`
- 포함 범위: `requirements.txt` + `requirements-optional.txt` + `requirements-dev.txt` 합집합
- 버전 정책: 버전 고정 없음(최신 설치)

## 2) Windows PowerShell 기준 재설치

프로젝트 루트(`D:\workspace\kait`)에서 실행:

```powershell
py -3.12 -m venv .venv_win
.\.venv_win\Scripts\Activate.ps1
python -m pip install -U pip setuptools wheel
python -m pip install -r kait_os_main\requirements-all-unpinned.txt
python -m pip install -r kait_os_main\requirements-browser-use-pinned.txt
python -m pip check
```

`requirements-all-unpinned.txt`는 이름 그대로 wheel artifact를 포함하지 않습니다. Browser-Use runtime을
검증하거나 client build에 포함할 때는 두 번째 명령으로 curated dependency bundle과 committed KAIT wheel을
반드시 설치합니다. 이 단계는 Browser-Use가 지원하는 `google-genai` 범위도 함께 복원합니다.

## 3) 빌드 전 검증(필수)

```powershell
python -m kait_os_main.platforms.client.build_preflight --config kait_os_main/platforms/client/client_profile.json --mode balanced --report build/client_preflight_report.json
```

- 실패 시 `build/client_preflight_report.json`에서 누락 모듈/레지스트리 불일치를 확인하고 보정합니다.
- 통과할 때까지 설치/수정 반복합니다.

## 4) 최종 freeze

```powershell
python -m pip freeze > build\requirements.freeze.winvenv.txt
```

## 5) 운영 팁

- exe 빌드 기준 환경은 `.venv_win` 하나로 고정하세요.
- WSL venv(`.venv/bin`)와 Windows venv(`.venv_win\Scripts`)를 혼용하지 마세요.
- 배포 재현성을 원하면, 검증 완료 후 freeze 결과를 별도 잠금 파일로 관리하세요.
