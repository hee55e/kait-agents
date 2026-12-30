# Tool Pack Map Index

도구를 "기능 목록"이 아니라 "실행 가능한 상태공간"으로 이해하기 위한 인덱스다.
UTCP 제작/검증은 항상 `UTCP_DEVELOPER_GUIDE.md` 계약을 우선 따른다.

---

## Documents

- `TOOL_PACK_MAP_AI_OS_EXCLUSIVE.md`
  - AI OS 전용 도메인 도구 맵 (Network/Trigger/Corpus/Graph/Toolsmith/Plan/Admin/Viewport/Voice/Screen/Memory/Context Filter 등)
- `TOOL_PACK_MAP_NATIVE_CONNECTORS.md`
  - Native Connector 도구 맵 (Filesystem/Terminal/System/Profile/Screen/Admin)

---

## Shared Contract

1. 도메인별 `올인원(unified)` 1개 + `원자 도구(atomic)` N개 구조를 기본으로 한다.
2. 도구 상태를 반드시 명시한다: `prod`, `beta`, `mvp`, `wip`, `draft`.
3. 미구현/미완은 도구 존재와 분리해서 표시한다(환각 도구 금지).
4. 실제 UTCP `name`은 snake_case canonical로 확정한다.
5. 문서와 코드가 충돌하면 코드가 우선이다.
