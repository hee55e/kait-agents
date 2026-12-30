"""Internal implementation package for events domain.

Flow map (read order):
1) `contracts.types`: 이벤트 타입/키/기본 payload 계약
2) `core.envelope`: trace id + envelope 정규화
3) `execution.model` / `execution.adapter`: 런타임 이벤트 모델 + SSE 변환
4) `flows.factory*`: 그래프/라이프사이클/툴링 이벤트 생성기

External modules MUST import from facade:
- `kait_os_main.core.common.events`
"""
