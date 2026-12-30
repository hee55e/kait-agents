"""
Connector Registry Facade

connectors/ 디렉토리 기준에서 레지스트리 단일화 포인트를 제공한다.
실제 구현은 services/connector_handlers/registry.py가 진실이다.
"""

from __future__ import annotations

from kait_os_main.services.connector_handlers.registry import ConnectorRegistry, connector_registry

__all__ = ["ConnectorRegistry", "connector_registry"]

