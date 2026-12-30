# DEPRECATED: Tool Generators

⚠️ **이 디렉토리는 보호받지 못하는 기술 부채(Technical Debt)로 선언되었습니다.**

### 🛑 폐기 이유
현재의 `openapi_to_utcp.py`, `universal_converter.py` 등의 로직은 하드코딩된 규칙에 기반한 수동 변환기입니다. 
이는 KAIT의 핵심 철학인 **Binding AI (Filling Mode)**에 의해 완전히 대체될 예정입니다.

### 🌅 미래 아키텍처 (Binding AI)
- **과거**: 수동 코드로 OpenAPI Spec을 파싱하여 UTCP JSON을 생성.
- **미래**: `Binding AI`가 OpenAPI 명세를 인지하고, 규격화된 UTCP 템플릿의 빈칸을 채워 완성된 매뉴얼을 생성.
- **결과**: 지능이 없는 복잡한 변환 코드(Generator)를 모두 제거하고, 지능(Binding AI)을 통해 동적으로 도구를 생성합니다.

### 📅 로드맵
- Phase 1: `Binding AI` 뷰포트 통합 (진행 중)
- Phase 2: 사용자 도구 제작 UI에 `Binding AI` (Filling Mode) 적용
- Phase 3: 본 `generators` 디렉토리 완전 삭제

---
*Created by Antigravity (as directed by the Architect)*
