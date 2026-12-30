# KAIT Plugin Manifest Contract

KAIT 외부 플러그인은 루트에 `kait.plugin.json`을 가져야 합니다.

- 스키마: `kait_os_main/core/plugins/kait_plugin_manifest.schema.json`
- CI 게이트: `python workbench/automation/plugin_contract_gate.py`
- 런타임 자동 주입: `kait_os_main/core/plugins/runtime_loader.py` (`load_runtime_plugins()`)
- 스캐폴드 생성기: `python workbench/automation/create_kait_plugin.py --plugin-id demo.plugin`

## 필수 필드

```json
{
  "id": "demo-plugin",
  "version": "0.1.0",
  "configSchema": {
    "type": "object",
    "additionalProperties": false,
    "properties": {}
  }
}
```

## 확장 선언 예시

```json
{
  "id": "demo-plugin",
  "version": "0.1.0",
  "configSchema": {
    "type": "object",
    "additionalProperties": false,
    "properties": {}
  },
  "extensions": {
    "processor_types": ["processors"],
    "context_filters": ["filters"],
    "tool_handlers": ["handlers"]
  }
}
```

각 경로는 plugin root 기준 상대경로여야 하며,
절대경로/`..`(상위 경로 탈출)는 계약 위반입니다.

## 확장 키 ↔ 레지스트리 매핑

- `processor_types` → `ProcessorTypeRegistry`
- `context_filters` → `FilterRegistry`
- `segment_types`, `segment_styles` → `SegmentRegistry`
- `tool_handlers` → `HandlerRegistry`
- `node_executors` → `NodeTypeRegistry`
- `edge_types` → `EdgeRegistry`
- `direct_providers` → `DirectRegistry`
- `input_parsers` → `InputParserRegistry`
- `session_types` → `SessionRegistry`
- `viewport_slots` → `ViewportSlotRegistry`
- `llm_providers` → `LLMProviderRegistry`
- `llm_formatters` → `FormatterRegistry`
- `embedding_providers` → `EmbeddingProviderRegistry`
- `rag_providers` → `RAGProviderRegistry`
- `stt_providers` → `STTProviderRegistry`
- `tts_providers` → `TTSProviderRegistry`
- `ocr_providers` → `OCRProviderRegistry`
- `image_editing_providers` → `ImageEditingProviderRegistry`
- `connector_manifests` → `ConnectorRegistry`

## 팀 공용 기준 (SSOT)

- 확장별 난이도/성숙도 매트릭스: `docs/plugin_extension_maturity_matrix.md`
- 매트릭스는 `contracts.py` 기준으로 고정되며, 확장 키 변경 PR은 매트릭스 동시 갱신이 필수입니다.

## 런타임 자동 주입

앱 startup 시 `load_runtime_plugins()`가 `kait.plugin.json`을 탐색/검증하고
확장 경로를 각 레지스트리의 `add_plugin_path()`로 자동 주입합니다.

- 기본 탐색 루트: `kait_plugins`, `plugins`, 앱 데이터 `plugins/`
- 오버라이드: `KAIT_PLUGIN_ROOTS=/abs/path/a,/abs/path/b`
- strict 모드: `KAIT_PLUGIN_RUNTIME_STRICT=true` (warning도 실패로 간주)

## 런타임 자동 핫리로드

앱 startup 시 `PluginRuntimeWatchService`가 debounce 기반 감시를 시작합니다.

- 변경 경로 분류:
  - runtime plugin roots: `refresh_runtime_plugins_for_app()`
  - handler manifests/source: manifest 단위 증분 reload
  - UTCP json: 증분 `reload_tool()` 또는 전체 `reload_all()`
- 적용 원칙:
  - 실행 중 요청은 스냅샷 격리로 보호
  - 자동 리로드는 다음 요청부터 반영

## 외부 플러그인 템플릿 생성

```bash
python3 workbench/automation/create_kait_plugin.py \
  --output ./plugins \
  --plugin-id acme.demo \
  --extensions processor_types,tool_handlers
```

생성기는 계약 검증을 통과하는 `kait.plugin.json`과 샘플 확장 스캐폴드를 함께 생성합니다.
