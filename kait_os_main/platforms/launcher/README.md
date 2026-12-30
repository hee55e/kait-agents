# KAIT Launcher

가벼운 온보딩 및 통합 실행 도구입니다.

## 기능

1. **의존성 체크**: Python, Node.js, Docker, Redis, PostgreSQL 상태 확인
2. **온보딩 UI**: GUI로 설정 마법사 제공
3. **Docker 컨테이너 관리**: Redis/PostgreSQL 원클릭 시작
4. **통합 실행**: 백엔드 + 프론트엔드(Electron) 동시 실행

## 빠른 실행 (개발 모드)

```powershell
cd D:\workspace\kait
python kait_os_main/platforms/launcher/kait_launcher.py
```

## EXE 빌드

```powershell
cd D:\workspace\kait
.\kait_os_main\venv\Scripts\Activate.ps1
pyinstaller kait_os_main/platforms/launcher/kait_launcher.spec --distpath dist --workpath build/launcher
```

## 출력

- `dist/KAIT_Launcher.exe` (약 10-15MB)

## 참고

이 런처는 메인 KAIT 엔진(`kait_engine.exe`)과 **별개**입니다.
- `KAIT_Launcher.exe`: 온보딩 + 서비스 관리 (가벼움)
- `kait_engine.exe`: 전체 AI 엔진 (무거움, 독립 실행)
