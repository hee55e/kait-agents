# routers/__init__.py
"""
KAIT 라우터 패키지 - 도메인별 구조화

도메인:
- ai/          : AI 인스턴스, 프로세서, 자동 생성
- conversation/: 대화, 세션, 음성
- execution/   : 그래프 실행, 트리거, 파이프라인
- tools/       : UTCP, MCP, 사용자 도구
- data/        : 코퍼스, 파일, 업로드
- connectors/  : 외부 연동, OAuth, 웹훅
- system/      : 인증, 설정, 관리

⚠️ LAZY LOADING:
이 패키지는 import 시점에 서브모듈을 자동으로 로드하지 않습니다.
각 라우터는 app.py에서 직접 경로로 import해야 합니다:

    from kait_os_main.routers.ai.processors import router as processors_router

기존 호환성 import (from routers import processors)는 지원되지 않습니다.
모든 import는 순환 참조와 startup hang을 방지하기 위해 제거되었습니다.
"""

# NO IMPORTS AT ALL
# 모든 라우터는 app.py에서 직접 경로로 import합니다
# 예: from kait_os_main.routers.ai.processors import router as processors_router
