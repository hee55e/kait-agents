# kait.contextops

`kait.contextops`는 plugin-first 운영을 위한 기준 플러그인입니다.

## 포함 확장

- `context_filters`: `filters/system_prompt_parts/custom/kait_contextops_filter`
- `tool_handlers`: `handlers/kait_contextops_handler`

## 동작

- context filter: 시스템 프롬프트에 plugin-first 실행 힌트를 주입
- tool handler: `kait_contextops_provider` 타입 호출을 결정적으로 처리

## 검증

```bash
python3 .github/scripts/plugin_contract_gate.py \
  --roots kait_plugins,plugins \
  --strict-warnings \
  --report workbench/reports/plugin_contract_gate.json
```
