"""Output Node - 그래프 출력 노드

Output 노드의 역할:
1. 터미널 노드: 그래프의 명시적 종료점
2. 출력 포맷팅: 결과를 특정 형식으로 변환
3. 출력 제어: persist, stream 여부 결정
"""

from .output_node import OutputFormat, OutputNodeExecutor, is_output_node

__all__ = ["OutputNodeExecutor", "is_output_node", "OutputFormat"]
