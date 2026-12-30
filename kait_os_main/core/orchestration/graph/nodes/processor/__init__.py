"""Processor Node - ProcessorUnit 참조 노드 실행기

이 노드는 저장된 ProcessorUnit을 참조하여 실행합니다.
response_segments 기본값은 ProcessorUnit의 processor_type manifest에서 상속됩니다.
"""

from .processor_node import ProcessorNodeExecutor

__all__ = ["ProcessorNodeExecutor"]
