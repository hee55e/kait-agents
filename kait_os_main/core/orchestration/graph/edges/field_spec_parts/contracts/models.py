"""Type models for edge field specifications."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class FieldDef:
    """
    단일 Edge 필드의 명세

    Attributes:
        name: 표준 필드명 (Edge 클래스 생성자 파라미터명과 일치)
        aliases: 허용되는 별칭 목록 (첫 번째가 기본)
        default: 기본값 (None이면 필수 필드)
        from_top_level: True면 edge_data에서 먼저 검색, False면 config(data)에서만
        python_type: 필드 타입 (검증용)
        description: 필드 설명 (DSL/UI용)
    """

    name: str
    aliases: Sequence[str] = field(default_factory=list)
    default: Any = None
    from_top_level: bool = True
    python_type: type | tuple[type, ...] | None = None
    description: str = ""

    def resolve(
        self,
        edge_data: dict[str, Any],
        config: dict[str, Any],
        *,
        fallback: Any = None,
    ) -> Any:
        """
        edge_data와 config에서 이 필드의 값을 해석합니다.

        검색 우선순위:
        1. from_top_level=True면 edge_data에서 각 alias 순서대로
        2. config(data)에서 각 alias 순서대로
        3. fallback 또는 default

        Args:
            edge_data: 최상위 edge 데이터
            config: edge_data["data"] 또는 {}
            fallback: 추가 폴백 값

        Returns:
            해석된 값
        """
        if fallback is not None:
            return fallback

        # Check aliases in order, checking both locations for each alias.
        # This allows a specific alias in config to override a generic alias
        # in top-level when it appears earlier in alias order.
        for alias in self.aliases:
            if self.from_top_level:
                val = edge_data.get(alias)
                if val is not None:
                    return val

            val = config.get(alias)
            if val is not None:
                return val

        return self.default


@dataclass(frozen=True)
class EdgeTypeSpec:
    """
    Edge 타입별 전체 필드 명세

    Attributes:
        edge_type: Edge 타입명 (linear, conditional, parallel 등)
        fields: 필드명 -> FieldDef 매핑
        required_fields: 필수 필드명 목록
        deprecated: True면 deprecated 타입
        deprecated_by: deprecated일 때 대체 타입
    """

    edge_type: str
    fields: dict[str, FieldDef] = field(default_factory=dict)
    required_fields: Sequence[str] = field(default_factory=list)
    deprecated: bool = False
    deprecated_by: str | None = None

    def resolve_all(
        self,
        edge_data: dict[str, Any],
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        모든 필드를 해석하여 딕셔너리로 반환합니다.

        Args:
            edge_data: 최상위 edge 데이터
            config: edge_data["data"] (None이면 자동 추출)

        Returns:
            필드명 -> 해석된 값
        """
        if config is None:
            config = edge_data.get("data", {})

        result = {}
        for name, field_def in self.fields.items():
            result[name] = field_def.resolve(edge_data, config)
        return result

    def validate(self, edge_data: dict[str, Any]) -> list[str]:
        """
        edge 데이터를 검증하고 문제점 목록을 반환합니다.

        Args:
            edge_data: 검증할 edge 데이터

        Returns:
            문제점 리스트 (비어있으면 정상)
        """
        issues = []
        config = edge_data.get("data", {})
        resolved = self.resolve_all(edge_data, config)

        for field_name in self.required_fields:
            if resolved.get(field_name) is None:
                issues.append(f"{self.edge_type} edge requires '{field_name}'")

        return issues


__all__ = ["FieldDef", "EdgeTypeSpec"]

