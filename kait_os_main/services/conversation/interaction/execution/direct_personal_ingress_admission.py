from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException, status

from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.execution.process_identity import (
    ExecutionProcessIdentity,
    get_bound_execution_process_identity,
)
from kait_os_main.services.execution.session_runnable_slot import (
    SessionRunnableAdmissionBlockedError,
    SessionRunnableSlotReceipt,
    assert_session_runnable_rollout_available,
    get_bound_session_runnable_slot_receipt,
    match_bound_session_runnable_slot_receipt,
)

from .direct_personal_ingress_support import (
    DirectPersonalIngressAuthorityError,
    DirectPersonalIngressDecision,
    clear_direct_personal_ephemeral_payload,
    is_authenticated_direct_personal_owner_input,
    register_direct_personal_ephemeral_payload,
    serialize_direct_personal_input_data,
)


class DirectPersonalIngressAdmissionMixin:
    async def _prepare_direct_personal_ingress_entry(
        self,
        *,
        request: ConversationTurnRequest,
        resolved_execution_id: str | None,
    ) -> DirectPersonalIngressDecision:
        if request.world_session_id is not None:
            return DirectPersonalIngressDecision(
                kind="world_bypass",
                request=request,
                execution_id=resolved_execution_id,
            )

        identity = get_bound_execution_process_identity()
        receipt = get_bound_session_runnable_slot_receipt()
        has_execution = bool(str(resolved_execution_id or "").strip())
        has_identity = isinstance(identity, ExecutionProcessIdentity)
        has_receipt = isinstance(receipt, SessionRunnableSlotReceipt)
        if has_execution or has_identity or has_receipt:
            if not (has_execution and has_identity and has_receipt):
                raise DirectPersonalIngressAuthorityError(
                    "personal runner re-entry requires execution_id, process identity, and slot receipt together"
                )
            if self._user_uuid is None or request.session_id is None:
                raise DirectPersonalIngressAuthorityError(
                    "personal runner re-entry requires an exact user and session scope"
                )
            matched = match_bound_session_runnable_slot_receipt(
                user_id=self._user_uuid,
                session_id=request.session_id,
                ai_instance_id=request.ai_instance_id,
                execution_id=resolved_execution_id,
                lease_owner=identity.lease_owner,
                process_generation=identity.process_generation,
            )
            if matched is None or matched.owner_epoch <= 0:
                raise DirectPersonalIngressAuthorityError(
                    "personal runner re-entry slot receipt is missing, stale, or belongs to another scope"
                )
            await self._verify_direct_personal_runner_reentry(
                request=request,
                execution_id=str(resolved_execution_id),
                process_identity=identity,
            )
            return DirectPersonalIngressDecision(
                kind="runner_reentry",
                request=request,
                execution_id=str(resolved_execution_id),
            )

        if self._user_uuid is None:
            raise DirectPersonalIngressAuthorityError(
                "direct personal conversation admission requires an authenticated user"
            )
        session_id = request.session_id or await self._resolve_personal_session_id(request)
        admitted_request = request
        if request.session_id != session_id or request.session_seed is None:
            admitted_request = request.model_copy(
                update={
                    "session_id": session_id,
                    "session_seed": request.session_seed or session_id,
                }
            )
        return DirectPersonalIngressDecision(
            kind="outer_admission",
            request=admitted_request,
            execution_id=None,
        )

    async def _verify_direct_personal_runner_reentry(
        self,
        *,
        request: ConversationTurnRequest,
        execution_id: str,
        process_identity: ExecutionProcessIdentity,
    ) -> None:
        async def _verify() -> None:
            from kait_os_main.services.execution import execution_lease

            state = await execution_lease.lock_execution_state_for_owned_lease(
                self.db,
                execution_id=UUID(execution_id),
                lease_owner=process_identity.lease_owner,
                process_generation=process_identity.process_generation,
            )
            if state is None:
                raise DirectPersonalIngressAuthorityError(
                    "personal runner re-entry could not prove the live execution lease and slot epoch"
                )
            expected_scope = (
                UUID(str(self._user_uuid)),
                UUID(str(request.session_id)),
                UUID(str(request.ai_instance_id)),
                UUID(str(execution_id)),
            )
            observed_scope = (
                UUID(str(state.user_id)),
                UUID(str(state.session_id)),
                UUID(str(state.ai_instance_id)),
                UUID(str(state.execution_id)),
            )
            if observed_scope != expected_scope:
                raise DirectPersonalIngressAuthorityError(
                    "personal runner re-entry execution scope does not match the conversation request"
                )

        await self._run_in_phase_db_scope(
            "conversation.direct_personal.reentry_verify",
            _verify,
        )


    async def _persist_direct_personal_execution(
        self,
        *,
        request: ConversationTurnRequest,
        execution_id: UUID,
        input_data: dict[str, Any],
    ) -> None:
        from kait_os_main.core.sessions import PersonalSession
        from kait_os_main.crud.ai import crud_cognitive_architecture
        from kait_os_main.crud.chat import crud_chat_session
        from kait_os_main.crud.execution import crud_execution_state
        from kait_os_main.services.execution.session_continuation_admission import (
            lock_session_continuation_scope,
        )

        ai_instance = await crud_cognitive_architecture.get_ai_instance(
            self.db,
            request.ai_instance_id,
        )
        if ai_instance is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="지정된 AI 인스턴스를 찾을 수 없습니다.",
            )
        if UUID(str(ai_instance.user_id)) != UUID(str(self._user_uuid)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="이 AI 인스턴스에 접근할 권한이 없습니다.",
            )
        await lock_session_continuation_scope(
            self.db,
            user_id=UUID(str(self._user_uuid)),
            session_id=UUID(str(request.session_id)),
            ai_instance_id=UUID(str(request.ai_instance_id)),
            allow_missing_session=True,
        )
        default_name = None
        try:
            default_name = PersonalSession.make_default_session_name(request.user_message)
        except Exception:
            default_name = None
        await crud_chat_session.upsert_session(
            db=self.db,
            session_id=UUID(str(request.session_id)),
            user_id=UUID(str(self._user_uuid)),
            ai_instance_id=UUID(str(request.ai_instance_id)),
            name=default_name,
        )
        await assert_session_runnable_rollout_available(
            self.db,
            user_id=UUID(str(self._user_uuid)),
            session_id=UUID(str(request.session_id)),
            ai_instance_id=UUID(str(request.ai_instance_id)),
        )
        from kait_os_main.services.execution.owner_input_attestation import (
            build_jwt_direct_personal_owner_input_admission,
        )

        owner_input_admission = None
        if is_authenticated_direct_personal_owner_input(request):
            owner_input_admission = build_jwt_direct_personal_owner_input_admission(
                execution_id=execution_id,
                user_id=UUID(str(self._user_uuid)),
                ai_instance_id=UUID(str(request.ai_instance_id)),
                session_id=UUID(str(request.session_id)),
            )
        await crud_execution_state.create_execution_state(
            db=self.db,
            execution_id=execution_id,
            session_id=UUID(str(request.session_id)),
            ai_instance_id=UUID(str(request.ai_instance_id)),
            user_id=UUID(str(self._user_uuid)),
            input_data=input_data,
            authenticated_owner_input_admission=owner_input_admission,
        )
        await self.db.commit()

    async def _admit_direct_personal_execution(
        self,
        *,
        request: ConversationTurnRequest,
        interrupt_mode: str,
        turn_id: str,
    ) -> UUID:
        if self._user_uuid is None or request.session_id is None:
            raise DirectPersonalIngressAuthorityError(
                "direct personal outer admission requires a user and materialized session"
            )
        execution_id = uuid4()
        ephemeral_marker = register_direct_personal_ephemeral_payload(
            execution_id=execution_id,
            user_id=UUID(str(self._user_uuid)),
            session_id=UUID(str(request.session_id)),
            ai_instance_id=UUID(str(request.ai_instance_id)),
            client_secrets=request.client_secrets,
            custom_tools=request.custom_tools,
        )
        input_data = serialize_direct_personal_input_data(
            request=request,
            interrupt_mode=interrupt_mode,
            turn_id=turn_id,
            ephemeral_marker=ephemeral_marker,
        )

        async def _persist() -> None:
            await self._persist_direct_personal_execution(
                request=request,
                execution_id=execution_id,
                input_data=input_data,
            )

        try:
            await self._run_in_phase_db_scope(
                "conversation.direct_personal.admission",
                _persist,
            )
        except SessionRunnableAdmissionBlockedError as exc:
            clear_direct_personal_ephemeral_payload(execution_id)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Session execution is temporarily unavailable. Please retry shortly.",
            ) from exc
        except BaseException:
            clear_direct_personal_ephemeral_payload(execution_id)
            raise
        return execution_id

    async def _settle_direct_personal_pending_execution(
        self,
        *,
        execution_id: UUID,
        reason: str,
        message: str,
    ) -> None:
        async def _settle() -> None:
            from kait_os_main.crud.execution import crud_execution_state
            from kait_os_main.db_models.execution_state import ExecutionStatus

            state = await crud_execution_state.get_execution_state(self.db, execution_id)
            if state is None or state.status != ExecutionStatus.PENDING:
                return
            settled = await crud_execution_state.cancel_execution(
                self.db,
                execution_id=execution_id,
                user_id=UUID(str(self._user_uuid)),
                reason=reason,
                reason_category="conflict",
                message=message,
            )
            if settled:
                await self.db.commit()

        await self._run_in_phase_db_scope(
            "conversation.direct_personal.pending_settle",
            _settle,
        )

__all__ = ["DirectPersonalIngressAdmissionMixin"]

