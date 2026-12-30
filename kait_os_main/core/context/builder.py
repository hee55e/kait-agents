# 파일명: core/context/builder.py
"""
컨텍스트 빌더 퍼사드
기존 공개 계약(ContextBuilder)은 유지하고, 내부 책임은 mixin으로 분리한다.
"""

from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.config import config
from kait_os_main.core.context.context_xml_renderer import ContextXmlRenderer
from kait_os_main.core.context.dispatch import ManifestFilterDispatcher

from .builder_parts.runtime.bootstrap import ContextBuilderBootstrapMixin
from .builder_parts.runtime.sensors import ContextSensorRuntime
from .builder_parts.execution.build import ContextBuilderExecutionMixin
from .builder_parts.preflight.ordering import ContextBuilderOrderingMixin
from .builder_parts.core.response import ContextBuilderResponseMixin

logger = logging.getLogger("kait_os_main.core.context.builder")


class ContextBuilder(
    ContextBuilderBootstrapMixin,
    ContextBuilderExecutionMixin,
    ContextBuilderResponseMixin,
    ContextBuilderOrderingMixin,
):
    """
    컨텍스트 빌더

    특징:
    - 단순한 순차 실행 (필터는 이전 결과를 참조할 수 있음)
    - WASM 지원 유지
    - 명확한 인터페이스
    """

    DEFAULT_FILTER_ORDER = config.DEFAULT_FILTER_ORDER

    def __init__(self):
        """
        Initializes the ContextBuilder.
        The filter classes are loaded by calling the initialize() method.
        """
        self.filter_classes = {}
        self.available_filters: dict[str, dict[str, Any]] = {}
        self.parallel_executor = None
        self.manifest_dispatcher: ManifestFilterDispatcher | None = None
        self.context_xml_renderer = ContextXmlRenderer()
        self.sensor_runtime = ContextSensorRuntime()

        logger.info(
            "[ContextBuilder] Initialized with an empty filter class registry. Call initialize() to load filters."
        )

