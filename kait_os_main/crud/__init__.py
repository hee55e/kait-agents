# 파일명: crud/__init__.py
"""
CRUD 모듈 - 도메인별 분류

구조:
- auth/       API 키, 사용자 인증
- chat/       채팅 메모리, 세션, 이미지
- ai/         AI 아키텍처, 컨텍스트 필터, 템플릿
- execution/  실행 상태, 샌드박스 노드
- corpus/     코퍼스 관리
- user/       사용자 커넥터, 설정, 도구

사용법:
    from kait_os_main.crud.ai import crud_cognitive_architecture
    from kait_os_main.crud.chat import crud_chat_memory
    from kait_os_main.crud.auth import crud_user
"""

from .crud_base import CRUDBase

__all__ = ["CRUDBase"]
