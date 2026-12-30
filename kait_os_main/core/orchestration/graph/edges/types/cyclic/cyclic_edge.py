"""
Cyclic edge public facade.

외부 모듈은 이 파일만 통해 cyclic 구현을 사용한다.
"""

from .cyclic_edge_parts import CycleStrategy, CyclicEdge

__all__ = ["CyclicEdge", "CycleStrategy"]
