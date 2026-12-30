"""
KAIT 서비스 패키지 - 도메인별 구조화

도메인:
- ai/          : AI 생성, 그래프 합성, 테스트
- execution/   : 그래프 실행, 오케스트레이션, 샌드박스
- tools/       : 도구 실행, 권한 관리
- events/      : 이벤트 버스, 트리거, 웹훅
- data/        : 코퍼스, 문서, 파일 파싱
- llm/         : LLM 팩토리, 토큰 카운터, TTS
- system/      : 인증, 설정, 인프라
- processors/  : 컨텍스트 빌더, 프로세서 타입
- quality/     : 품질 게이트, 수정 추적

기존 서브디렉토리 (유지):
- connector_handlers/ : 커넥터 핸들러
- conversation/       : 대화 서비스
- db/                 : 데이터베이스
- execution_logs/     : 실행 로그
- oauth/              : OAuth
- processor_runner/   : 프로세서 러너
- terminal/           : 터미널
- bootstrap/          : 부트스트랩

하위 호환성:
- 기존 import 경로는 stub 파일로 지원 (예: services/llm_factory.py)
- 새 경로 권장: from kait_os_main.services.llm.llm_factory import get_llm_provider
"""

from __future__ import annotations

# 순환 import 방지를 위해 패키지 import는 하지 않음
# 개별 모듈은 stub 파일 또는 직접 경로로 import
# 예: from kait_os_main.services.llm.llm_factory import get_llm_provider (stub 사용)
# 예: from kait_os_main.services.llm.llm_factory import get_llm_provider (직접 경로)
