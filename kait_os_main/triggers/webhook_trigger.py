"""Webhook trigger handler - receives HTTP requests from external services."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from .base import TriggerHandler

if TYPE_CHECKING:
    from .base import TriggerDispatchCallable, TriggerServiceContext

logger = logging.getLogger(__name__)


class WebhookTriggerHandler(TriggerHandler):
    """HTTP 웹훅 트리거 - 외부 서비스에서 호출 시 AI 실행.

    API 트리거와 달리 서명 검증을 지원하고,
    별도의 웹훅 엔드포인트(/webhooks/{webhook_id})를 사용합니다.

    Config:
        - secret: 서명 검증용 비밀키 (선택)
        - signature_header: 서명 헤더 이름 (기본: X-Webhook-Signature)
        - signature_algorithm: 서명 알고리즘 (기본: sha256)
        - start_node_id: 시작 노드 (선택)
        - input_payload: 기본 페이로드 (선택)
    """

    async def _register_impl(
        self,
        *,
        services: TriggerServiceContext,
        dispatch: TriggerDispatchCallable,
    ) -> bool:
        """웹훅 트리거 등록 - 웹훅 레지스트리에 등록."""
        webhook_service = getattr(services, "webhook_service", None)
        if not webhook_service:
            logger.warning(
                "Webhook trigger '%s' cannot be registered without WebhookService",
                self.trigger_id,
            )
            return False

        await webhook_service.register_webhook(
            ai_instance_id=self.context.ai_instance_id,
            trigger=self.definition,
            dispatch=dispatch,
        )
        logger.debug(
            "Webhook trigger '%s' registered for AI %s",
            self.trigger_id,
            self.context.ai_instance_id,
        )
        return True

    def get_secret(self) -> str | None:
        """서명 검증용 비밀키 반환."""
        return self.definition.config.get("secret")

    def get_signature_header(self) -> str:
        """서명 헤더 이름 반환."""
        return self.definition.config.get("signature_header", "X-Webhook-Signature")

    def get_signature_algorithm(self) -> str:
        """서명 알고리즘 반환."""
        return self.definition.config.get("signature_algorithm", "sha256")
