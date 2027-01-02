# -*- coding: utf-8 -*-
"""세션 검색 임베딩은 구성되지 않은 제공자를 호출하지 않는다.

외부 사용자 보고(2026-01-02, 무닌 3차): Mock 채팅 뒤 세션 검색 임베딩이
OPENAI_API_KEY 없이도 기본 OpenAI 임베딩을 호출·재시도하며 ERROR 로그를
쌓았다. 원인은 두 가지가 겹친 것이다.

1. ``resolve_embedding_provider_readiness``가 memory/corpus 경로에만 적용되고
   세션 검색 경로(``schedule_session_turn_search_embedding`` 등)에는 없었다.
2. ``VectorService._embed_with_retry``가 모든 예외를 3회 재시도했다. 키 부재는
   확정적 구성 오류라 재시도해도 성공할 수 없고, 배치 실패가 텍스트별 재시도로
   증폭됐다.

이 테스트는 네 방향을 고정한다:
- 키 없음: 세션 임베딩 쓰기/읽기/예약이 제공자를 호출하지 않고 skip된다
- 키 없음: 확정적 구성 오류는 재시도되지 않고 배치 fan-out도 없다
- 키 있음: 기존 동작(준비됨)이 그대로 유지된다
- 기존 memory 인덱싱 문구는 그대로다(하위 호환)
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from kait_os_main.core.common import session_turn_search_embedding as ste
from kait_os_main.core.memory.embedding import vector_service as vs
from kait_os_main.core.memory.embedding.vector_service import (
    EmbeddingProviderNotConfiguredError,
    VectorService,
    resolve_embedding_provider_readiness,
)

_ENV_KEY = "OPENAI_API_KEY"
_CONFIG_KEY = "OPENAI_API_KEY"


@pytest.fixture(autouse=True)
def _no_openai_key(monkeypatch):
    """기본 상태: OpenAI 키 없음, 제공자 openai."""
    from kait_os_main.core.config import Config

    monkeypatch.setattr(Config, "EMBEDDING_PROVIDER", "openai", raising=False)
    monkeypatch.setattr(Config, _CONFIG_KEY, None, raising=False)
    monkeypatch.delenv(_ENV_KEY, raising=False)
    vs._LOGGED_EMBEDDING_CONFIGURATION_REASONS.clear()
    ste._LOGGED_READINESS_REASONS.clear()
    yield
    vs._LOGGED_EMBEDDING_CONFIGURATION_REASONS.clear()
    ste._LOGGED_READINESS_REASONS.clear()


def _fresh_service(provider: str = "openai") -> VectorService:
    """싱글톤을 거치지 않는 VectorService 인스턴스(테스트 격리)."""
    service = object.__new__(VectorService)
    service.provider = provider
    service.model = "text-embedding-3-small"
    service.dimensions = None
    service.batch_size = 10
    service.api_key = None
    service._initialized = True
    service._embedder = None
    return service


def _projection(key: str = "turn-1"):
    return SimpleNamespace(
        document_key=key,
        ai_instance_id=None,
        search_text="hello",
        user_id="u1",
    )


# ---------------------------------------------------------------------------
# 1. readiness: 키 없음 → 준비 안 됨, 목적별 문구
# ---------------------------------------------------------------------------


def test_readiness_reports_missing_key_with_purpose_wording():
    ready, reason = resolve_embedding_provider_readiness(None, "openai", purpose="session turn search embedding")
    assert ready is False
    assert reason is not None
    assert "OPENAI_API_KEY" in reason
    assert "session turn search embedding skipped until configured" in reason


def test_readiness_legacy_memory_wording_is_unchanged():
    """기존 memory 인덱싱 호출자는 같은 문구를 받아야 한다(하위 호환)."""
    ready, reason = resolve_embedding_provider_readiness(None, "openai")
    assert ready is False
    assert "memory indexing skipped until configured" in reason
    assert "MEMORY_ENABLED=true" in reason


def test_readiness_is_true_when_key_is_present(monkeypatch):
    from kait_os_main.core.config import Config

    monkeypatch.setattr(Config, _CONFIG_KEY, "sk-test-synthetic", raising=False)
    ready, reason = resolve_embedding_provider_readiness(None, "openai", purpose="session turn search embedding")
    assert ready is True
    assert reason is None


def test_unknown_provider_is_not_blocked():
    """키가 필요 없다고 알려진 제공자(레지스트리 밖)는 막지 않는다."""
    ready, reason = resolve_embedding_provider_readiness(None, "nonexistent-provider")
    assert ready is True
    assert reason is None


# ---------------------------------------------------------------------------
# 2. 세션 임베딩 경로: 키 없으면 제공자를 호출하지 않는다
# ---------------------------------------------------------------------------


def test_schedule_returns_none_without_calling_provider(monkeypatch):
    monkeypatch.setattr(ste, "session_turn_embedding_enabled", lambda *a, **k: True)
    called = {"n": 0}

    def _boom(*a, **k):
        called["n"] += 1
        raise AssertionError("provider path must not run when not ready")

    monkeypatch.setattr(ste, "index_session_turn_search_embeddings_safely", _boom)
    result = ste.schedule_session_turn_search_embedding([_projection()])
    assert result is None
    assert called["n"] == 0


def test_index_returns_zero_without_calling_provider(monkeypatch):
    called = {"n": 0}

    def _boom(*a, **k):
        called["n"] += 1
        raise AssertionError("VectorService must not be constructed when not ready")

    monkeypatch.setattr(vs, "VectorService", _boom)
    count = asyncio.run(ste.index_session_turn_search_embeddings([_projection()]))
    assert count == 0
    assert called["n"] == 0


def test_search_returns_empty_without_calling_provider(monkeypatch):
    monkeypatch.setattr(ste, "session_turn_embedding_search_enabled", lambda *a, **k: True)
    called = {"n": 0}

    def _boom(*a, **k):
        called["n"] += 1
        raise AssertionError("VectorService must not be constructed when not ready")

    monkeypatch.setattr(vs, "VectorService", _boom)
    docs = asyncio.run(ste.search_session_turn_embeddings("query", user_id="u1"))
    assert docs == []
    assert called["n"] == 0


def test_readiness_reason_is_logged_once_across_repeated_calls(monkeypatch, caplog):
    monkeypatch.setattr(ste, "session_turn_embedding_enabled", lambda *a, **k: True)
    with caplog.at_level("WARNING"):
        for _ in range(5):
            ste.schedule_session_turn_search_embedding([_projection()])
    readiness_lines = [r for r in caplog.records if "session turn search embedding skipped" in r.getMessage()]
    assert len(readiness_lines) == 1


def test_stats_reports_provider_readiness(monkeypatch):
    async def _run():
        return await ste.session_turn_embedding_stats(user_id="u1")

    stats = asyncio.run(_run())
    assert stats["provider_ready"] is False
    assert "OPENAI_API_KEY" in (stats["provider_readiness_reason"] or "")


# ---------------------------------------------------------------------------
# 3. 확정적 구성 오류는 재시도하지 않는다
# ---------------------------------------------------------------------------


def test_ensure_embedder_raises_configuration_error_before_constructing():
    service = _fresh_service()
    with pytest.raises(EmbeddingProviderNotConfiguredError):
        service._ensure_embedder()
    assert service._embedder is None


def test_ensure_embedder_does_not_raise_when_key_present(monkeypatch):
    from kait_os_main.core.config import Config
    import kait_os_main.core.embedding_direct as ed

    monkeypatch.setattr(Config, _CONFIG_KEY, "sk-test-synthetic", raising=False)

    class _StubEmbedder:
        def __init__(self, provider, config):
            self.provider = SimpleNamespace(query_instruction="")
            self.model = config.get("model")

    monkeypatch.setattr(ed, "DirectEmbedding", _StubEmbedder)
    service = _fresh_service()
    service._ensure_embedder()
    assert service._embedder is not None


def test_embed_with_retry_does_not_retry_configuration_error(monkeypatch):
    service = _fresh_service()
    attempts = {"n": 0}

    async def _always_config_error(text, is_query=False):
        attempts["n"] += 1
        raise EmbeddingProviderNotConfiguredError("OPENAI_API_KEY missing")

    monkeypatch.setattr(service, "embed_text", _always_config_error)
    with pytest.raises(EmbeddingProviderNotConfiguredError):
        asyncio.run(service._embed_with_retry("hello", max_retries=3, base_delay=0.0))
    assert attempts["n"] == 1


def test_embed_with_retry_still_retries_transient_error(monkeypatch):
    service = _fresh_service()
    attempts = {"n": 0}

    async def _transient_then_ok(text, is_query=False):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise TimeoutError("transient")
        return [0.1, 0.2]

    monkeypatch.setattr(service, "embed_text", _transient_then_ok)
    result = asyncio.run(service._embed_with_retry("hello", max_retries=3, base_delay=0.0))
    assert result == [0.1, 0.2]
    assert attempts["n"] == 3


def test_batch_configuration_error_does_not_fan_out(monkeypatch):
    service = _fresh_service()
    calls = {"n": 0}

    class _Embedder:
        async def embed_documents(self, texts):
            calls["n"] += 1
            raise ValueError("OpenAI API key is required")

    service._embedder = _Embedder()
    with pytest.raises(EmbeddingProviderNotConfiguredError):
        asyncio.run(service._embed_batches_sequential([([0, 1], ["a", "b"])]))
    assert calls["n"] == 1


def test_embed_text_logs_configuration_error_as_warning_not_error(monkeypatch, caplog):
    service = _fresh_service()

    class _Embedder:
        async def embed_documents(self, texts):
            raise ValueError("OpenAI API key is required")

    service._embedder = _Embedder()
    with caplog.at_level("DEBUG"):
        with pytest.raises(EmbeddingProviderNotConfiguredError):
            asyncio.run(service.embed_text("hello"))
    error_records = [r for r in caplog.records if r.levelname == "ERROR"]
    assert error_records == []
