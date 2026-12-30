# Context Filter Browser - 설계 문서

> **Version**: 1.0.0
> **Created**: 2025-12-11
> **Goal**: "Manifest가 곧 UI다" - 하드코딩 없이 확장 가능한 필터 설정 UI

---

## 1. 아키텍처 개요

### 1.1 핵심 철학

```
Backend manifest.json → Frontend FilterConfigRenderer → 자동 생성된 UI
```

- **단일 진실의 원천**: 백엔드 `manifest.json`의 `config_schema`가 UI 스키마
- **하드코딩 최소화**: 새 필터 추가 시 프론트엔드 수정 불필요
- **일관성**: ToolBrowser와 동일한 UX 패턴

### 1.2 디렉토리 구조 미러링

```
Backend (kait_os_main)                        Frontend (kait_studio)
─────────────────                        ─────────────────────
core/context/filters/                    src/components/context_filters/
├── system_prompt_parts/                 ├── FilterBrowser.jsx           # 메인 모달
│   └── base/                            ├── FilterBrowserHeader.jsx     # 검색/필터
│       └── project_filter/              ├── FilterCategoryNav.jsx       # 좌측 네비게이션
│           ├── project_filter.py        ├── FilterGrid.jsx              # 필터 카드 그리드
│           └── manifest.json ←─────────→├── FilterDetailPanel.jsx       # 우측 상세 패널
├── history_parts/                       ├── FilterConfigRenderer.jsx    # 🔑 manifest 기반 UI 생성기
└── user_prompt_parts/                   └── widgets/                    # 커스텀 위젯들
                                             ├── FilePickerWidget.jsx
                                             ├── FolderPickerWidget.jsx
                                             └── FolderConfigWidget.jsx
```

---

## 2. 컴포넌트 설계

### 2.1 FilterBrowser (메인 모달)

**역할**: ToolBrowser와 동일한 패턴의 필터 전체보기/설정 모달

**진입점**: ProcessorEditor의 컨텍스트 필터 섹션 → `⤢` 아이콘 클릭

```jsx
// 두 가지 모드
<FilterBrowser
  mode="browse"   // 단순 탐색
  mode="select"   // 선택 + 설정 후 적용
/>
```

**레이아웃**:
```
┌─────────────────────────────────────────────────────────────────┐
│ Header: 제목 | 검색 | 뷰모드 | Apply(n) | 닫기                  │
├─────────┬───────────────────────────────────────┬───────────────┤
│ Left    │ Center                                │ Right         │
│ ─────── │ ────────────────────────────────────  │ ──────────    │
│ Category│ Filter Cards (Grid/List)              │ Detail Panel  │
│ Nav     │                                       │               │
│         │ ┌─────┐ ┌─────┐ ┌─────┐               │ [Filter Info] │
│ [SYS]   │ │Time │ │AI   │ │Proj │               │               │
│ [HIS]   │ │     │ │Prof │ │ect  │               │ [Config Form] │
│ [USR]   │ └─────┘ └─────┘ └─────┘               │  ↑            │
│ [MUL]   │                                       │  manifest     │
│         │                                       │  기반 자동생성│
└─────────┴───────────────────────────────────────┴───────────────┘
```

### 2.2 FilterConfigRenderer (핵심 컴포넌트)

**역할**: `manifest.json`의 `config_schema`를 읽어 동적 UI 생성

**입력**:
```javascript
{
  manifest: {
    config_schema: {
      type: "object",
      properties: {
        enabled: { type: "boolean", label: "활성화", default: true },
        max_context_length: { type: "integer", label: "최대 길이", default: 200000 },
        files: { type: "array", ui_type: "file_picker_multi", ... }
      }
    }
  },
  config: { enabled: true, max_context_length: 150000, files: [...] },
  onChange: (newConfig) => { ... }
}
```

**렌더링 로직**:
```javascript
function FilterConfigRenderer({ manifest, config, onChange }) {
  const schema = manifest.config_schema || {}
  const properties = schema.properties || {}

  return Object.entries(properties).map(([key, prop]) => {
    // 1. ui_type이 있으면 커스텀 위젯
    if (prop.ui_type) {
      return renderCustomWidget(key, prop, config[key], onChange)
    }

    // 2. type 기반 기본 위젯
    switch (prop.type) {
      case 'boolean': return <BooleanField ... />
      case 'integer': return <NumberField ... />
      case 'string':  return <TextField ... />
      case 'array':   return <ArrayField ... />
      case 'object':  return <NestedConfigField ... />
    }
  })
}
```

### 2.3 커스텀 위젯 매핑

| ui_type | 위젯 컴포넌트 | 용도 |
|---------|---------------|------|
| `file_picker_multi` | FilePickerWidget | 파일 다중 선택 (경로만 저장) |
| `folder_picker` | FolderPickerWidget | 폴더 단일 선택 |
| `folder_config_multi` | FolderConfigWidget | 폴더 스캔 설정 (복잡) |
| `project_file_attachment` | ProjectFileAttachmentWidget | 프로젝트 파일 첨부 (base64 콘텐츠 저장) |

### 2.4 Workspace Filter vs Project Filter 차이점

| 항목 | Workspace Filter | Project Filter |
|------|------------------|----------------|
| **저장 방식** | 경로만 저장 (실시간 읽기) | base64 콘텐츠 저장 (영구 저장) |
| **files 형식** | `["relative/path.py"]` | `[{filename, content, file_path, mime_type, size}]` |
| **폴더** | 단일 root_path 기준 | 여러 폴더 + 스캔 옵션 |
| **드래그앤드롭** | 미지원 | 지원 ✓ |
| **용도** | 코드베이스 실시간 컨텍스트 | 문서/참조자료 영구 첨부 |
| **ui_type** | `file_picker_multi` | `project_file_attachment` |

**ProjectFileAttachmentWidget 기능:**
- 드래그앤드롭 파일 업로드 (base64 변환)
- 파일 선택기 버튼 (브라우저 파일 선택)
- 경로 지정 버튼 (FolderTreeBrowser 연동)
- 파일 크기/포함여부 표시
- 중복 파일 자동 건너뛰기

---

## 3. 데이터 흐름

### 3.1 필터 목록 로드

```
[1] FilterBrowser 열림
      ↓
[2] apiClient.listGroupedFilters()
      ↓
[3] GET /filters/grouped
      ↓
[4] Backend: manifest 로드 + DB 필터 병합
      ↓
[5] Response:
    {
      "system_prompt_parts": [
        { filter_id, name, filter_type, output_type, manifest: {...} },
        ...
      ],
      "history_parts": [...],
      ...
    }
```

### 3.2 필터 설정 편집

```
[1] 필터 카드 클릭
      ↓
[2] FilterDetailPanel에 필터 정보 표시
      ↓
[3] FilterConfigRenderer가 manifest.config_schema 읽기
      ↓
[4] UI 자동 생성 (토글, 숫자, 텍스트, 커스텀 위젯)
      ↓
[5] 사용자 설정 변경
      ↓
[6] onChange → pendingFilterConfig 업데이트
      ↓
[7] "Apply" 클릭 → ProcessorEditor로 콜백
```

### 3.3 ProcessorEditor 연동

```javascript
// ProcessorEditor.jsx
// ⚠️ 중요: 백엔드 필터들은 processor.config.<filter_key>에서 설정을 읽습니다.
// perception_config 컬럼이 아닌 config 컬럼에 저장해야 합니다!

// filter_type(manifest) → config_key(backend) 매핑
const filterTypeToConfigKey = {
  workspace: 'workspace_filter',
  project: 'project_filter',
  persistent_asset: 'persistent_asset_filter',
  rag: 'rag_filter',
  pipeline: 'pipeline_filter_config',
}

const handleOpenFilterBrowser = () => {
  openFilterBrowser('select', (selectedFilterIds, filterConfigs) => {
    // 1. perception_pipeline 업데이트
    // 2. config.<filter_key>에 필터 설정 저장 (kait_test_ui 패턴)
    const updatedConfig = { ...processor.config }
    Object.entries(filterConfigs).forEach(([filterType, cfg]) => {
      const configKey = filterTypeToConfigKey[filterType] || filterType
      updatedConfig[configKey] = cfg
    })

    setProcessor(prev => ({
      ...prev,
      perception_pipeline: selectedFilterIds,
      config: updatedConfig,
    }))
  })
}
```

---

## 4. Store 설계 (Zustand)

### 4.1 uiStore 확장

```javascript
// stores/slices/uiStore.js
filterBrowserOpen: false,
filterBrowserMode: 'browse',  // 'browse' | 'select'
filterBrowserCallback: null,

openFilterBrowser: (mode, callback) => set({
  filterBrowserOpen: true,
  filterBrowserMode: mode,
  filterBrowserCallback: callback,
}),

closeFilterBrowser: () => set({
  filterBrowserOpen: false,
  filterBrowserMode: 'browse',
  filterBrowserCallback: null,
}),

completeFilterBrowserSelection: (selectedFilters, filterConfigs) => {
  const callback = get().filterBrowserCallback
  if (callback) callback(selectedFilters, filterConfigs)
  get().closeFilterBrowser()
},
```

### 4.2 filterBrowserStore (새로 생성)

```javascript
// stores/slices/filterBrowserStore.js
allFilters: [],
groupedFilters: {},
filtersLoading: false,
filtersError: null,

filterSearchQuery: '',
selectedFilterCategory: 'all',  // 'all' | 'system_prompt_parts' | ...
focusedFilterId: null,

pendingFilterSelection: [],      // 선택된 필터 ID 목록
pendingFilterConfigs: {},        // { filter_type: config }

loadAllFilters: async () => { ... },
getFilteredFilters: () => { ... },
toggleFilterSelection: (filterId) => { ... },
updateFilterConfig: (filterType, config) => { ... },
```

---

## 5. 구현 순서

### Phase 1: 기본 구조 (FilterBrowser)
1. FilterBrowser.jsx - 메인 모달 껍데기
2. FilterBrowserHeader.jsx - 검색바
3. FilterCategoryNav.jsx - 좌측 카테고리 (output_type별)
4. FilterGrid.jsx - 필터 카드 그리드

### Phase 2: 상세 패널 + 설정 렌더러
5. FilterDetailPanel.jsx - 우측 상세 정보
6. FilterConfigRenderer.jsx - manifest 기반 UI 생성기
7. 기본 위젯들 (Boolean, Number, String, Array)

### Phase 3: 커스텀 위젯
8. FilePickerWidget.jsx - 파일 선택기
9. FolderPickerWidget.jsx - 폴더 선택기
10. FolderConfigWidget.jsx - 폴더 스캔 설정

### Phase 4: 연동 + 테스트
11. ProcessorEditor 연동 (⤢ 아이콘 추가)
12. Store 액션 연결
13. E2E 테스트

---

## 6. manifest.json 확장 규격

기존 manifest에 UI 힌트 추가:

```json
{
  "config_schema": {
    "properties": {
      "field_name": {
        "type": "string",
        "label": "표시 이름",
        "description": "필드 설명",
        "default": "기본값",
        "helper": "도움말 텍스트",
        "placeholder": "입력 힌트",

        // 타입별 추가 옵션
        "minimum": 0,          // integer
        "maximum": 100,        // integer
        "step": 10,            // integer (range용)
        "pattern": "regex",    // string

        // 커스텀 위젯 지정
        "ui_type": "file_picker_multi",

        // 조건부 표시
        "show_when": { "other_field": true }
      }
    }
  }
}
```

---

## 7. 기존 코드와의 일관성

### ToolBrowser 패턴 재사용

| ToolBrowser | FilterBrowser |
|-------------|---------------|
| ToolBrowserHeader | FilterBrowserHeader |
| ToolCategoryNav | FilterCategoryNav |
| ToolGrid | FilterGrid |
| ToolDetailPanel | FilterDetailPanel |
| toolBrowserStore | filterBrowserStore |
| openToolBrowser() | openFilterBrowser() |

### 스타일 일관성

- 동일한 modal-overlay 스타일
- 동일한 Grid/List 뷰 토글
- 동일한 카테고리 네비게이션 패턴
- 동일한 선택/적용 플로우

---

## 8. 테스트 시나리오

### 8.1 기본 플로우
1. ProcessorEditor 열기
2. 컨텍스트 필터 섹션의 ⤢ 아이콘 클릭
3. FilterBrowser 모달 열림 확인
4. 카테고리별 필터 목록 확인
5. 필터 클릭 → 상세 패널 표시 확인
6. 설정 변경 → UI 반응 확인
7. Apply → ProcessorEditor 반영 확인

### 8.2 커스텀 위젯 테스트
1. Project Filter 선택
2. 파일 선택기 (file_picker_multi) 작동 확인
3. 폴더 선택기 (folder_config_multi) 작동 확인
4. 설정 저장 후 재로드 시 유지 확인

### 8.3 엣지 케이스
1. manifest 없는 필터 처리
2. 잘못된 config_schema 처리
3. 빈 필터 목록 처리
4. 검색 결과 없음 처리
