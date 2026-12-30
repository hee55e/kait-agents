"""Webhook registry and verification service."""

from __future__ import annotations

import hashlib
import hmac
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from kait_os_main.schemas.cognitive_architecture import TriggerDefinition

logger = logging.getLogger(__name__)

WebhookDispatchCallable = Callable[[UUID, TriggerDefinition, dict[str, Any]], Awaitable[None]]


# External webhook bodies are untrusted event data. These keys belong to
# server-owned execution/admission envelopes and must never be promoted from a
# caller-controlled payload.
_RESERVED_EXTERNAL_PAYLOAD_KEYS = frozenset(
    {
        "_trigger_execution_id",
        "actor",
        "delegation",
        "runtime_wake",
        "session_binding",
        "start_node_id",
        "source",
        "user_id",
        "ai_instance_id",
        "execution_id",
        "parent_execution_id",
        "parent_tool_call_id",
        "worker_fact_terminal_parent_continuation",
        "goal_continue",
        "goal_continuation",
        "processor_termination",
        "input_injection_owner",
        "durable_owner_input_boundary",
        "durable_actor_input_boundary",
        "projection_kind",
        "projection_source",
        "ticket_id",
        "tool_call_id",
        "result_digest",
        "result_ssot",
        "worker_fact_result_digest",
        "worker_fact_result_ssot",
    }
)


def sanitize_external_webhook_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Return event data with server-owned authority fields removed.

    The sanitized event is deliberately nested under ``external_event`` by the
    dispatcher so arbitrary provider fields cannot overwrite trigger config or
    internal execution identity.
    """

    if not isinstance(payload, dict):
        return {}
    return {
        str(key): value
        for key, value in payload.items()
        if str(key).strip().lower() not in _RESERVED_EXTERNAL_PAYLOAD_KEYS
    }


@dataclass
class RegisteredWebhook:
    """등록된 웹훅 정보."""

    ai_instance_id: UUID
    trigger: TriggerDefinition
    dispatch: WebhookDispatchCallable
    secret: str | None = None
    signature_header: str = "X-Webhook-Signature"
    signature_algorithm: str = "sha256"


class WebhookService:
    """웹훅 레지스트리 및 검증 서비스.

    외부 서비스(GitHub, Stripe 등)에서 오는 웹훅을 처리합니다.
    서명 검증을 통해 요청의 무결성을 확인합니다.
    """

    def __init__(self) -> None:
        # webhook_id -> RegisteredWebhook
        self._webhooks: dict[str, RegisteredWebhook] = {}

    async def register_webhook(
        self,
        *,
        ai_instance_id: UUID,
        trigger: TriggerDefinition,
        dispatch: WebhookDispatchCallable,
    ) -> str:
        """웹훅을 레지스트리에 등록합니다.

        Returns:
            webhook_id: 웹훅 식별자 (ai_instance_id:trigger_id)
        """
        webhook_id = f"{ai_instance_id}:{trigger.trigger_id}"

        config = trigger.config or {}
        webhook = RegisteredWebhook(
            ai_instance_id=ai_instance_id,
            trigger=trigger,
            dispatch=dispatch,
            secret=config.get("secret"),
            signature_header=config.get("signature_header", "X-Webhook-Signature"),
            signature_algorithm=config.get("signature_algorithm", "sha256"),
        )

        self._webhooks[webhook_id] = webhook
        logger.info("Registered webhook: %s", webhook_id)
        return webhook_id

    async def unregister_webhook(self, webhook_id: str) -> bool:
        """웹훅 등록 해제."""
        if webhook_id in self._webhooks:
            del self._webhooks[webhook_id]
            logger.info("Unregistered webhook: %s", webhook_id)
            return True
        return False

    def get_webhook(self, webhook_id: str) -> RegisteredWebhook | None:
        """등록된 웹훅 조회."""
        return self._webhooks.get(webhook_id)

    def list_webhooks(self) -> dict[str, dict[str, Any]]:
        """모든 등록된 웹훅 목록."""
        return {
            webhook_id: {
                "ai_instance_id": str(webhook.ai_instance_id),
                "trigger_id": webhook.trigger.trigger_id,
                "has_secret": webhook.secret is not None,
                "signature_header": webhook.signature_header,
            }
            for webhook_id, webhook in self._webhooks.items()
        }

    def list_webhooks_for_ai(self, ai_instance_id: UUID) -> dict[str, dict[str, Any]]:
        """특정 AI Instance의 웹훅 목록."""
        ai_id_str = str(ai_instance_id)
        return {
            webhook_id: info for webhook_id, info in self.list_webhooks().items() if info["ai_instance_id"] == ai_id_str
        }

    def prune_webhooks_for_ai(self, ai_instance_id: UUID, active_trigger_ids: set[str]) -> int:
        """AI 인스턴스에서 제거된 웹훅 트리거를 정리."""
        prefix = f"{ai_instance_id}:"
        removed = 0
        for webhook_id in list(self._webhooks.keys()):
            if not webhook_id.startswith(prefix):
                continue
            trigger_id = webhook_id[len(prefix) :]
            if trigger_id in active_trigger_ids:
                continue
            self._webhooks.pop(webhook_id, None)
            removed += 1
        return removed

    def verify_signature(
        self,
        webhook_id: str,
        payload: bytes,
        signature: str,
    ) -> bool:
        """웹훅 서명 검증.

        Args:
            webhook_id: 웹훅 식별자
            payload: 요청 본문 (raw bytes)
            signature: 서명 값 (헤더에서 추출)

        Returns:
            True only when a configured secret validates the signature.
        """
        webhook = self._webhooks.get(webhook_id)
        if not webhook:
            logger.warning("Webhook not found: %s", webhook_id)
            return False

        # Public webhooks fail closed without a configured secret. A future
        # explicitly sandboxed public-untrusted mode must be a separate policy,
        # not an implicit authentication bypass.
        if not webhook.secret:
            logger.warning("Webhook secret is not configured: %s", webhook_id)
            return False

        # 서명 형식 파싱: "sha256=abc123" 또는 "abc123"
        if "=" in signature:
            algo_prefix, sig_value = signature.split("=", 1)
        else:
            sig_value = signature
            algo_prefix = webhook.signature_algorithm

        # Algorithm identity is part of the admission contract. Do not log and
        # continue with a different prefix, and do not silently fall back to
        # sha256 for an unsupported configured value.
        normalized_algorithm = str(webhook.signature_algorithm or "").strip().lower()
        if algo_prefix.lower() != normalized_algorithm:
            logger.warning(
                "Signature algorithm mismatch: expected %s, got %s",
                normalized_algorithm,
                algo_prefix,
            )
            return False
        digestmod = getattr(hashlib, normalized_algorithm, None)
        if not callable(digestmod):
            logger.warning("Unsupported webhook signature algorithm: %s", normalized_algorithm)
            return False

        # HMAC 계산
        expected = hmac.new(
            webhook.secret.encode("utf-8"),
            payload,
            digestmod,
        ).hexdigest()

        # 타이밍 공격 방지를 위한 상수 시간 비교
        is_valid = hmac.compare_digest(expected.lower(), sig_value.lower())

        if not is_valid:
            logger.warning("Invalid webhook signature for %s", webhook_id)

        return is_valid

    async def dispatch_webhook(
        self,
        webhook_id: str,
        payload: dict[str, Any],
    ) -> bool:
        """웹훅 이벤트 디스패치.

        Args:
            webhook_id: 웹훅 식별자
            payload: 요청 본문 (파싱된 JSON)

        Returns:
            True if dispatch was successful
        """
        webhook = self._webhooks.get(webhook_id)
        if not webhook:
            logger.error("Cannot dispatch: webhook %s not found", webhook_id)
            return False

        try:
            configured_input = webhook.trigger.config.get("input_payload", {})
            if not isinstance(configured_input, dict):
                configured_input = {}
            safe_external_event = sanitize_external_webhook_payload(payload)
            merged_payload = {
                **configured_input,
                "external_event": safe_external_event,
            }

            await webhook.dispatch(
                webhook.ai_instance_id,
                webhook.trigger,
                merged_payload,
            )
            logger.info("Dispatched webhook %s successfully", webhook_id)
            return True
        except Exception:
            logger.exception("Failed to dispatch webhook %s", webhook_id)
            return False


# 글로벌 싱글톤
_webhook_service: WebhookService | None = None


def get_webhook_service() -> WebhookService:
    """웹훅 서비스 싱글톤 반환."""
    global _webhook_service
    if _webhook_service is None:
        _webhook_service = WebhookService()
    return _webhook_service


def set_webhook_service(service: WebhookService) -> None:
    """웹훅 서비스 인스턴스 설정 (테스트용)."""
    global _webhook_service
    _webhook_service = service
