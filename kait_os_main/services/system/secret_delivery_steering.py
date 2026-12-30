"""Server-side steering after a one-shot secret has been stored.

A stored secret is not a finished turn. The card exists so the assistant can act on a value it
never saw, and the Owner's press means "continue with this". The login card already carries that
meaning, and it carries it from the server: nothing types a message into the transcript on the
Owner's behalf. This module is the same shape for the secret card, so the two cards steer the same
way instead of one of them having no continuation at all.

Two facts decide everything here:

- **The value is never in the notice.** The notice names the destination the Owner approved, which
  the card already showed in plain sight. Putting the value in would defeat the reason the card
  seals it, and would leak it into every later context window.
- **The card is usually spent after its turn ended.** A reply that declares a card finishes before
  the Owner can read it and type, so a live injection into the declaring turn would mostly find
  nothing left to wake. The successor continuation is the path that actually applies: it is admitted
  through the same session-continuation machinery the rest of the runtime uses, and while the
  declaring turn is still running that admission defers behind it rather than racing the reply that
  produced the card.

Failure to steer never changes the stored verdict. The value reached its destination; a continuation
that could not be admitted is a separate, recoverable fact.
"""
from __future__ import annotations

import logging
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

logger = logging.getLogger(__name__)

SECRET_DELIVERY_STEERING_SOURCE = "secret_delivery_steering"
# The destination the Owner approved, as one line. Kept identical in shape to what the card showed.
_NOTICE = (
    "The Owner delivered the value for {target} through a one-shot secret card. "
    "The value is stored at that destination and is deliberately absent from this notice. "
    "Use the authorized integration that resolves the value internally. Never read, echo, or put "
    "the value in a tool argument. Storage is not verification of provider access and does not "
    "authorize additional actions or spending. Continue only the Owner's original task."
)


def _target(destination: Any) -> tuple[str, str] | None:
    """The destination exactly as the delivery layer validated it, never a looser shape.

    The notice is model-context text built from this key, so a caller that reached here without a
    successful `deliver` must not be able to put arbitrary text into the model's context. Reusing
    the delivery validator keeps one owner for the rule instead of two that can drift.
    """
    from kait_os_main.services.system.secret_delivery import normalize_destination

    return normalize_destination(destination)


def _metadata(*, owner_id: UUID, request_id: UUID) -> dict[str, Any]:
    """Model-context notice only: never a chat message the Owner did not write.

    This mirrors the login card's save notice exactly. `user_visible_projection` is false and the
    actor is marked synthetic, so the transcript does not gain a bubble attributed to the Owner.
    """
    return {
        "input_injection_id": str(uuid5(request_id, "secret-delivery-steering")),
        "is_meta": True,
        "visibility": "model_context",
        "user_visible_projection": False,
        "exclude_from_compaction_original_user_prompt": True,
        "actor": {
            "kind": "owner_user",
            "id": str(owner_id),
            "account_id": str(owner_id),
            "origin": "protected_card_action",
            "synthetic": True,
        },
    }


async def steer_stored_secret(
    *,
    owner_id: UUID,
    execution_id: UUID,
    key_id: str,
    destination: Any,
    session_factory: Any | None = None,
    enqueue_execution: Any | None = None,
) -> bool:
    """Admit one continuation that tells the assistant its value arrived.

    Returns whether a continuation was admitted. A `False` is not a delivery failure: the value is
    already stored, and the caller keeps reporting that verdict.
    """
    target = _target(destination)
    if target is None or not key_id:
        return False

    from kait_os_main.crud.execution.crud_execution_state import (
        create_execution_state,
        get_execution_state_for_user,
    )
    from kait_os_main.db_models.execution_state import ExecutionState
    from kait_os_main.services.execution.execution_backend import enqueue_graph_execution
    from kait_os_main.services.execution.process_identity import build_execution_process_identity
    from kait_os_main.services.execution.session_continuation_admission import (
        admit_session_continuation,
        mark_session_continuation_candidate,
        publish_session_continuation_exact_claim,
    )
    from kait_os_main.services.execution.session_runtime_state_events import (
        publish_session_runtime_state_event_snapshot,
    )

    if session_factory is None:
        from kait_os_main.db_models.database import AsyncSessionLocal

        session_factory = AsyncSessionLocal

    # Derived from the offer, so a retried submit names the same continuation instead of minting a
    # second turn for one press. The offer is single-use, so this is a second guard, not the first.
    request_id = uuid5(NAMESPACE_URL, f"kait-secret-delivery:{key_id}")
    successor_id = uuid5(request_id, "secret-delivery-successor")
    identity = build_execution_process_identity(component=SECRET_DELIVERY_STEERING_SOURCE)

    scope: tuple[UUID, UUID, UUID] | None = None
    admission = None
    async with session_factory() as db:
        source = await get_execution_state_for_user(db, execution_id, owner_id)
        if source is None or source.session_id is None:
            logger.warning("Secret delivery steering has no owned session scope")
            return False
        scope = (source.user_id, source.session_id, source.ai_instance_id)
        child = await db.get(ExecutionState, successor_id)
        if child is None:
            child = await create_execution_state(
                db,
                execution_id=successor_id,
                recovery_source_execution_id=execution_id,
                user_id=source.user_id,
                session_id=source.session_id,
                ai_instance_id=source.ai_instance_id,
                input_data=mark_session_continuation_candidate(
                    {
                        "source": SECRET_DELIVERY_STEERING_SOURCE,
                        "ai_instance_id": str(source.ai_instance_id),
                        "session_id": str(source.session_id),
                        "input_type": "text",
                        "interrupt_mode": "save",
                        "attachments": [],
                        "user_message": _NOTICE.format(target=f"{target[0]} · {target[1]}"),
                        "metadata": {
                            "source": SECRET_DELIVERY_STEERING_SOURCE,
                            "turn_id": str(uuid5(request_id, "secret-delivery-turn")),
                            **_metadata(owner_id=owner_id, request_id=request_id),
                        },
                    },
                    source=SECRET_DELIVERY_STEERING_SOURCE,
                ),
            )
        admission = await admit_session_continuation(
            db, state=child, process_generation=identity.process_generation,
        )
        await db.commit()

    if admission is not None and admission.should_enqueue:
        await publish_session_continuation_exact_claim(
            execution_id=successor_id,
            claim_token=admission.publication_claim_token,
            process_generation=identity.process_generation,
            session_factory=session_factory,
            enqueue_execution=enqueue_execution or enqueue_graph_execution,
        )

    if scope is not None:
        user_id, session_id, ai_instance_id = scope
        async with session_factory() as db:
            await publish_session_runtime_state_event_snapshot(
                db=db,
                user_id=user_id,
                session_id=session_id,
                source=SECRET_DELIVERY_STEERING_SOURCE,
                execution_id=successor_id,
                owner_profile_id=ai_instance_id,
            )
    return True


__all__ = ["SECRET_DELIVERY_STEERING_SOURCE", "steer_stored_secret"]
