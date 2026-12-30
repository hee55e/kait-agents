"""프로세스 전역 공유 SSL 검증 컨텍스트.

httpx/각 SDK는 클라이언트를 만들 때마다 SSL 컨텍스트를 새로 빌드하고, 그 비용의
사실상 전부가 CA 번들 로드(~1s 동기)다. 클라이언트 생성이 이벤트루프 위에서
일어나면 그 시간 동안 모든 스트림이 멈춘다 (2026-07-15/18 py-spy 실측).

이 모듈은 CA 로드를 프로세스당 1회로 고정한다. LLM provider의 client factory는
`http_client=DefaultAsyncHttpxClient(verify=shared_verify_context())` 형태로
주입해 cold construction 비용을 ~1s → 수십 ms로 줄인다.

주의: 반환된 SSLContext는 공유 객체다. 호출자가 옵션을 변경(mutate)하면 안 된다.
custom CA/verify=False가 필요한 경로는 이 헬퍼를 쓰지 말고 자체 컨텍스트를 만들 것.
"""

from __future__ import annotations

import logging
import ssl
import threading

import httpx

logger = logging.getLogger(__name__)

_shared_context: ssl.SSLContext | None = None
_lock = threading.Lock()


def shared_verify_context() -> ssl.SSLContext:
    """기본 검증(certifi CA) SSL 컨텍스트를 프로세스당 1회만 빌드해 반환한다."""
    global _shared_context
    if _shared_context is None:
        with _lock:
            if _shared_context is None:
                _shared_context = httpx.create_ssl_context()
                logger.info("[shared_ssl] Built process-wide SSL verify context")
    return _shared_context
