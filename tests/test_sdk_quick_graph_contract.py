# -*- coding: utf-8 -*-
"""SDK quick-create 그래프가 서버 `CognitivePipelineSchema` 계약을 지키는지 검증한다.

외부 사용자 보고(2026-01-02): `kait_sdk/quick.py`의 quick-create가
`nodes`를 리스트로, 진입점을 `metadata.entry_node`에 넣어 보냈고
서버는 `nodes`를 dict로, 진입점을 `entry_node_id`로 요구해 HTTP 400이 났다.

이 테스트는 SDK가 만든 그래프를 **서버의 실제 검증 함수**에 넣어 통과를 확인한다.
두 계약이 다시 갈라지면 여기서 실패한다.
"""

from pathlib import Path

import pytest

from kait_os_main.kait_sdk.quick import QuickCreateMixin
from kait_os_main.schemas.jsonb_validation_validators import validate_cognitive_pipeline

SDK_DIR = Path(__file__).resolve().parents[1] / "kait_os_main" / "kait_sdk"
PROCESSOR_ID = "11111111-1111-1111-1111-111111111111"


def test_quick_single_node_graph_satisfies_server_schema():
    graph = QuickCreateMixin._single_node_graph(PROCESSOR_ID)

    validated = validate_cognitive_pipeline(graph)

    assert list(validated.nodes) == ["main"]
    assert validated.entry_node_id == "main"
    assert str(validated.nodes["main"].processor_id) == PROCESSOR_ID


def test_quick_graph_keeps_canonical_shape_not_legacy_shape():
    graph = QuickCreateMixin._single_node_graph(PROCESSOR_ID)

    assert isinstance(graph["nodes"], dict), "서버는 nodes를 dict로 요구한다"
    assert graph["entry_node_id"] == "main", "서버는 최상위 entry_node_id를 요구한다"
    assert "metadata" not in graph, "진입점을 metadata에 숨기지 않는다"


def test_sdk_sources_do_not_emit_legacy_graph_shape():
    """SDK 어느 모듈도 리스트 nodes + metadata.entry_node 형태를 만들지 않는다."""
    offenders = []
    for path in sorted(SDK_DIR.rglob("*.py")):
        text = path.read_text(encoding="utf-8", errors="replace")
        if '"metadata": {"entry_node"' in text or "'metadata': {'entry_node'" in text:
            offenders.append(str(path.relative_to(SDK_DIR)))

    assert offenders == [], f"legacy 그래프 형태를 만드는 SDK 모듈: {offenders}"


def test_server_schema_rejects_the_legacy_shape():
    """계약의 반대 방향도 고정한다 — legacy 형태는 서버가 거부해야 한다."""
    legacy = {
        "nodes": [{"id": "main", "processor_id": PROCESSOR_ID, "type": "processor"}],
        "edges": [],
        "metadata": {"entry_node": "main"},
    }

    with pytest.raises(Exception) as exc:
        validate_cognitive_pipeline(legacy)

    assert "nodes" in str(exc.value) or "entry_node_id" in str(exc.value)
