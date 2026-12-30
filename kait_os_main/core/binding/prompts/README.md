# Binding Prompt Assets

> **Overview**: Context-aware System Prompt Modular Repository.
> **Scope**: Viewport 및 모드별 프롬프트 에셋과 조립 로직 관리.

## Mechanism

### 1. Common Assets
- **`templates.py` Definition**: 바인딩 모드별 필수 준수 사항 및 출력 포맷 템플릿.
- **`strategies.py` Definition**: 편집 모드(Replace, Append, Insertion)별 텍스트 변형 전략 정의.

### 2. Specialized Rules (Viewport-specific)
- **Viewport Isolation**: `browser/` 등 유형별 환경 특화 스크립트(`scripts.py`) 및 규칙(`rules.py`) 격리 구조.

### 3. Prompt Assembler
- **Assembly Factory**: `assembler.py` 기반 `viewport_type` 맞춤형 에셋 결합 및 최종 프롬프트 생성 로직.

## Evolution Protocol
- **General Layer Reusability**: `common/` 레이어 우선 활용 원칙.
- **Dependency Isolation Policy**: 환경 종속 스크립트 및 규칙의 하위 디렉토리 격리 배치 강제.

---
*Reference: [KAIT Meta-Documentation Protocol]*
