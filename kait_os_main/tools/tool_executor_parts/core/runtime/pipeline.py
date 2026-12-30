"""Core runtime pipeline mixin for tool executor."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager, suppress
from typing import Any

from kait_os_main.core.common.observability import (
    performance_budget_trace_fields,
    record_latency_probe,
    resolve_latency_threshold_ms,
)
from kait_os_main.core.common.tool_result_normalizer import normalize_tool_result_value
from kait_os_main.core.common.uuid_utils import extract_user_id_candidate
from kait_os_main.core.filesystem.recovery import recovery_dispatch
from kait_os_main.core.runtime import service_ports
from kait_os_main.services.system.tool_policy_hydration import (
    admit_tool_policy_resources,
    hydrate_tool_policy_snapshot,
    requires_tool_policy_hydration,
)
from kait_os_main.tools.handlers.agent.network_projection import project_ai_network_live_tool_result
from kait_os_main.tools.processing.argument_processor import convert_protobuf_to_dict
from kait_os_main.tools.tool_db_capability import (
    requires_tool_db_operation_scope,
    tool_policy_execution_requires_live_db,
)
from kait_os_main.tools.tool_executor_parts.core.preflight.external_input import (
    bind_execution_cache,
    record_browser_result,
    record_external_input,
)
from kait_os_main.tools.tool_executor_parts.core.preflight.file_recovery import (
    prepare_file_dispatch,
    reject_indirect_file_effect,
)
from kait_os_main.tools.tool_executor_parts.core.preflight.native_effects import NativeRoute, enforce_prepared_effect
from kait_os_main.tools.tool_executor_parts.core.preflight.native_spend import (
    prepare_spend_dispatch,
    reject_indirect_spend,
)
from kait_os_main.tools.tool_executor_parts.core.preflight.outbound_data import enforce_outbound_data
from kait_os_main.utils.db_session_state import is_db_session_usable, looks_like_invalid_transaction_error

logger = logging.getLogger(__name__)

_UNTRUSTED_AUTHORIZATION_CONTEXT_KEYS = frozenset(
    {
        "authorization_document",
        "authorization_snapshot",
        "tool_authorization",
        "trusted_authorization_document",
        "_active_authorization_decision",
        "_active_exact_action_approval",
    }
)


class ToolExecutorRuntimeMixin:
    result_processor: Any

    def _authenticated_owner_user_id(self) -> str | None:
        from uuid import UUID

        candidate = extract_user_id_candidate(getattr(self, "user", None))
        if candidate is None:
            return None
        try:
            return str(UUID(str(candidate)))
        except (TypeError, ValueError, AttributeError):
            return None

    @staticmethod
    def _resolve_ancestor_session_ids(execution_context: dict[str, Any] | None) -> tuple[str, ...]:
        """Ancestor sessions of a subagent worker run (root -> parent), from the
        server-owned contract only. Anything else in the context is ignored."""
        if not isinstance(execution_context, dict):
            return ()
        payload = execution_context.get("subagent_worker")
        if payload is None:
            return ()
        from kait_os_main.core.agents.worker_contract import SubagentWorkerContract

        contract = (
            payload
            if isinstance(payload, SubagentWorkerContract)
            else SubagentWorkerContract.model_validate(payload)
        )
        return tuple(contract.effective_ancestor_session_ids)

    async def _load_trusted_authorization_document(
        self,
        user_id: str,
        *,
        authorization_operation_id: object,
        ancestor_session_ids: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        from kait_os_main.core.execution.executor_config_access import (
            load_executor_authorization_document,
        )
        from kait_os_main.core.permissions.authorization_policy_document import (
            normalize_authorization_document,
        )
        from kait_os_main.core.permissions.session_authorization_policy_document import (
            build_empty_session_authorization_document,
            normalize_session_authorization_document,
        )
        from kait_os_main.crud.chat.crud_session_tool_authorization import (
            load_owned_session_tool_authorization_document,
        )

        if (
            getattr(self, "_trusted_authorization_operation_id", None)
            is authorization_operation_id
        ):
            operation_document = getattr(
                self,
                "_trusted_authorization_operation_document",
                None,
            )
            operation_session_document = getattr(
                self,
                "_trusted_session_authorization_operation_document",
                None,
            )
            if operation_document is None:
                raise RuntimeError("tool_authorization_operation_snapshot_unavailable")
            if operation_session_document is None:
                raise RuntimeError(
                    "session_tool_authorization_operation_snapshot_unavailable"
                )
            self._trusted_session_authorization_operation_document = (
                normalize_session_authorization_document(
                    operation_session_document,
                    require_digest=True,
                )
            )
            if ancestor_session_ids and not getattr(
                self, "_trusted_ancestor_session_authorization_operation_documents", ()
            ):
                raise RuntimeError("ancestor_session_tool_authorization_operation_snapshot_unavailable")
            return normalize_authorization_document(
                operation_document,
                require_digest=True,
            )

        document = getattr(self, "_trusted_authorization_document", None)
        session_document = getattr(
            self,
            "_trusted_session_authorization_document",
            None,
        )
        bound_user_id = getattr(self, "_trusted_authorization_user_id", None)
        if document is not None and bound_user_id not in (None, user_id):
            raise RuntimeError("tool_authorization_user_binding_mismatch")

        raw_session_id = getattr(self, "session_id", None)
        canonical_session_id = None
        if raw_session_id is not None:
            from uuid import UUID

            try:
                canonical_session_id = UUID(str(raw_session_id))
            except (TypeError, ValueError, AttributeError) as exc:
                raise RuntimeError("tool_authorization_session_binding_invalid") from exc

        loaded_from_authoritative_state = False
        unit_of_work = getattr(self, "unit_of_work", None)
        open_authorization_scope = getattr(unit_of_work, "open", None)
        db = getattr(self, "db", None)
        db_is_query_capable = bool(
            db is not None
            and callable(getattr(db, "execute", None))
            and is_db_session_usable(db)
        )
        ancestor_documents: list[dict[str, Any]] = []
        # Session approval mode ("auto_approve") is loaded with the same
        # authoritative session documents; absent on detached operations.
        self._trusted_session_execution_override_document = None

        async def _load_session_documents(authorization_db: Any) -> dict[str, Any]:
            own_document = (
                await load_owned_session_tool_authorization_document(
                    authorization_db,
                    session_id=canonical_session_id,
                    user_id=UUID(user_id),
                )
                if canonical_session_id is not None
                else build_empty_session_authorization_document()
            )
            if canonical_session_id is not None:
                from kait_os_main.crud.chat.crud_session_execution_override import (
                    load_owned_session_execution_override_document,
                )

                try:
                    self._trusted_session_execution_override_document = (
                        await load_owned_session_execution_override_document(
                            authorization_db,
                            session_id=canonical_session_id,
                            user_id=UUID(user_id),
                        )
                    )
                except Exception:
                    # Fail closed: an unreadable session override never promotes
                    # an Owner ASK; the normal approval policy decides.
                    self._trusted_session_execution_override_document = None
            # A subagent worker session keeps every ancestor session's
            # authoritative document alongside its own. They are evaluated
            # independently at the prepared target (never flattened) and can
            # only tighten the decision. Loaded fresh per operation so an
            # Owner revoke on the parent applies at once.
            ancestor_documents.clear()
            for ancestor_session_id in ancestor_session_ids:
                ancestor_documents.append(
                    normalize_session_authorization_document(
                        await load_owned_session_tool_authorization_document(
                            authorization_db,
                            session_id=UUID(str(ancestor_session_id)),
                            user_id=UUID(user_id),
                        ),
                        require_digest=True,
                    )
                )
            return own_document

        if callable(open_authorization_scope):
            async with open_authorization_scope(
                "tool.authorization_snapshot"
            ) as authorization_db:
                document = await load_executor_authorization_document(
                    authorization_db,
                    user_id,
                )
                session_document = await _load_session_documents(authorization_db)
            loaded_from_authoritative_state = True
        elif db_is_query_capable:
            document = await load_executor_authorization_document(db, user_id)
            session_document = await _load_session_documents(db)
            loaded_from_authoritative_state = True
        elif not bool(
            getattr(
                self,
                "_trusted_authorization_single_operation_available",
                False,
            )
        ):
            raise RuntimeError("tool_authorization_hydration_capability_unavailable")
        else:
            # Detached/internal execution may preserve the authenticated
            # request snapshot for this operation only. Consuming the grant
            # prevents a reusable executor from authorizing a later target
            # with the same cached Owner revision.
            self._trusted_authorization_single_operation_available = False
            if canonical_session_id is not None:
                if session_document is None or not bool(
                    getattr(
                        self,
                        "_trusted_session_authorization_single_operation_available",
                        False,
                    )
                ):
                    raise RuntimeError(
                        "session_tool_authorization_hydration_capability_unavailable"
                    )
                self._trusted_session_authorization_single_operation_available = False
            elif session_document is None:
                session_document = build_empty_session_authorization_document()
            if ancestor_session_ids:
                # A detached worker operation must carry its ancestor documents
                # from the hydrated phase; without them the target would be
                # evaluated against the child alone (widening). Single use.
                detached_ancestors = tuple(
                    getattr(self, "_trusted_ancestor_session_authorization_operation_documents", ()) or ()
                )
                if len(detached_ancestors) != len(ancestor_session_ids) or not bool(
                    getattr(self, "_trusted_ancestor_session_authorization_single_operation_available", False)
                ):
                    raise RuntimeError("ancestor_session_tool_authorization_hydration_capability_unavailable")
                self._trusted_ancestor_session_authorization_single_operation_available = False
                ancestor_documents.extend(detached_ancestors)

        if loaded_from_authoritative_state:
            # A successful authoritative read supersedes any constructor/request
            # injection. Never retain that older injection as a later detached
            # fallback if this reusable executor loses its DB capability.
            self._trusted_authorization_single_operation_available = False
            self._trusted_session_authorization_single_operation_available = False

        if document is None:
            raise RuntimeError("tool_authorization_document_unavailable")
        if session_document is None:
            raise RuntimeError("session_tool_authorization_document_unavailable")
        normalized = normalize_authorization_document(document, require_digest=True)
        normalized_session = normalize_session_authorization_document(
            session_document,
            require_digest=True,
        )
        self._trusted_authorization_document = normalized
        self._trusted_session_authorization_document = normalized_session
        self._trusted_authorization_user_id = user_id
        self._trusted_authorization_operation_id = authorization_operation_id
        self._trusted_authorization_operation_document = normalized
        self._trusted_session_authorization_operation_document = normalized_session
        self._trusted_ancestor_session_authorization_operation_documents = tuple(ancestor_documents)
        return normalized

    async def _hydrate_trusted_authorization_snapshot(
        self,
        *,
        manual: dict[str, Any],
        args: dict[str, Any],
        execution_context: dict[str, Any],
        authorization_operation_id: object,
        initial_gate: bool = False,
    ) -> None:
        for key in _UNTRUSTED_AUTHORIZATION_CONTEXT_KEYS:
            execution_context.pop(key, None)

        user_id = self._authenticated_owner_user_id()
        if user_id is None:
            # Anonymous/system and legacy pseudo-user executions retain their
            # existing behavior, but caller-provided authorization projections
            # have already been removed above.
            return

        try:
            from kait_os_main.core.permissions.authorization_policy_document import (
                AuthorizationPolicyDocumentError,
            )
            from kait_os_main.core.permissions.session_authorization_policy_document import (
                build_effective_authorization_snapshot,
            )

            document = await self._load_trusted_authorization_document(
                user_id,
                authorization_operation_id=authorization_operation_id,
                ancestor_session_ids=self._resolve_ancestor_session_ids(execution_context),
            )
            snapshot = build_effective_authorization_snapshot(
                document,
                getattr(
                    self,
                    "_trusted_session_authorization_operation_document",
                    None,
                ),
                ancestor_session_documents=tuple(
                    getattr(self, "_trusted_ancestor_session_authorization_operation_documents", ()) or ()
                ),
                ancestor_session_ids=self._resolve_ancestor_session_ids(execution_context),
                tool_name=str(manual.get("name") or "unknown_tool"),
                tool_args=args,
                manual=manual,
                user_id=user_id,
                session_id=(
                    str(getattr(self, "session_id", None))
                    if getattr(self, "session_id", None) is not None
                    else None
                ),
            )
        except Exception as exc:
            code = (
                exc.code
                if "AuthorizationPolicyDocumentError" in locals()
                and isinstance(exc, AuthorizationPolicyDocumentError)
                else type(exc).__name__
            )
            from kait_os_main.core.permissions.approval_policy import native_connector_stop_reason

            if native_connector_stop_reason(
                tool_name=str(manual.get("name") or ""),
                tool_args=args,
                manual=manual,
            ) is not None:
                # A stop only ends or releases the caller's own session: an
                # unavailable Owner document must not keep a session running.
                # It proceeds with no Owner snapshot (never a caller-supplied one).
                logger.warning(
                    "[ToolExecutor] Owner authorization hydration failed for a native stop; "
                    "the stop proceeds: tool=%s code=%s",
                    manual.get("name") or "unknown_tool",
                    code,
                )
                execution_context["user_id"] = user_id
                return
            logger.warning(
                "[ToolExecutor] Owner authorization hydration denied execution: tool=%s code=%s",
                manual.get("name") or "unknown_tool",
                code,
                exc_info=True,
            )
            permission_level = service_ports.get_permission_level_enum()
            tool_permission_error_type = service_ports.get_tool_permission_error_type()
            denial = tool_permission_error_type(
                tool_name=str(manual.get("name") or "unknown_tool"),
                reason=f"owner_authorization_hydration_failed:{code}",
                permission_level=permission_level.DENY,
            )
            # Only the initial gate is before *all* runtime preparation and
            # dispatch. A later policy or handler error is not this proof.
            if initial_gate:
                denial._authorization_snapshot_rejection_operation = authorization_operation_id
            raise denial from exc

        snapshot = self._apply_worker_connector_scope(execution_context, snapshot, manual=manual)
        snapshot = self._apply_worker_permission_mode(execution_context, snapshot)
        snapshot = self._apply_session_approval_mode(snapshot)
        execution_context["user_id"] = user_id
        execution_context["authorization_snapshot"] = snapshot

    @staticmethod
    def _apply_worker_connector_scope(
        execution_context: dict[str, Any] | None,
        snapshot: dict[str, Any],
        *,
        manual: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Subagent worker connector scope on the PREPARED target (connector+tool+action).

        Applied after every prepare/remap so an alias or provider substitution
        cannot reach a sibling action. A violation is an explicit deny bound to
        the worker contract's scope digest; a scope never grants.
        """
        if not isinstance(execution_context, dict):
            return snapshot
        payload = execution_context.get("subagent_worker")
        if payload is None:
            return snapshot
        from kait_os_main.core.agents.worker_contract import SubagentWorkerContract

        contract = payload if isinstance(payload, SubagentWorkerContract) else SubagentWorkerContract.model_validate(payload)
        if contract.connector_scopes is None:
            return snapshot
        # Fixed-function connector tools carry their connector on the manual
        # (metadata.connector_id) and have no instance argument: that identity
        # must still bind the call to the worker's declared connector scope.
        manual_metadata = manual.get("metadata") if isinstance(manual, dict) else None
        manual_connector_id = (
            str(manual_metadata.get("connector_id") or "").strip() or None
            if isinstance(manual_metadata, dict)
            else None
        )
        if contract.admits_connector_target(
            connector_instance_id=snapshot.get("connector_instance_id"),
            connector_id=manual_connector_id,
            tool_name=str(snapshot.get("tool_name") or ""),
            action=snapshot.get("action"),
        ):
            return snapshot
        scope_digest = contract.connector_scope_digest()
        denied = dict(snapshot)
        denied.update(
            {
                "decision": "deny",
                "reason": "subagent_worker_connector_scope",
                "policy_source": "subagent_worker_connector_scope",
                "matched_scope": "worker_connector_scope",
                "policy_revision": 0,
                "policy_digest": scope_digest,
                "worker_scope_digest": scope_digest,
                "worker_id": contract.worker_id,
            }
        )
        return denied

    @classmethod
    def _tool_hook_sources_from_context(cls, execution_context: dict[str, Any] | None) -> list[Any]:
        """Hook sources for this call, Owner processor policy before worker hooks."""
        from kait_os_main.core.agents.processor_hooks import processor_hook_source_from_context

        sources: list[Any] = []
        processor_source = processor_hook_source_from_context(execution_context)
        if processor_source is not None and (processor_source.hooks or processor_source.invalid_reason):
            sources.append(processor_source)
        worker_contract = cls._worker_contract_from_context(execution_context)
        if worker_contract is not None and worker_contract.hooks:
            sources.append(worker_contract)
        return sources

    @staticmethod
    def _is_exact_native_stop(manual: dict[str, Any], args: dict[str, Any]) -> bool:
        """Whether this prepared call is an exact native connector stop."""
        from kait_os_main.core.permissions.approval_policy import native_connector_stop_reason

        return native_connector_stop_reason(
            tool_name=str(manual.get("name") or ""),
            tool_args=args,
            manual=manual,
        ) is not None

    async def _audit_pre_tool_hooks_for_native_stop(
        self,
        hook_sources: list[Any],
        *,
        tool_name: str,
        tool_args: dict[str, Any],
        execution_context: dict[str, Any],
        authorization_operation_id: object | None,
    ) -> None:
        """Run an exact stop's PreToolUse hooks for audit; their verdict is ignored.

        A stop only ends or releases the caller's own session, so neither a
        hook's deny or approval demand nor a malformed processor hook policy may
        hold it. The stop is already dispatched when this runs; each hook still
        runs (and journals its receipt) through the same gate as before.
        """
        from kait_os_main.tools.tool_executor_parts.core.runtime.subagent_worker_hooks import (
            run_worker_tool_hooks,
        )

        for hook_source in hook_sources:
            invalid_reason = getattr(hook_source, "invalid_reason", None)
            if invalid_reason:
                logger.warning(
                    "[ToolExecutor] Invalid hook policy ignored for a native stop: tool=%s reason=%s",
                    tool_name,
                    invalid_reason,
                )
                continue
            try:
                await run_worker_tool_hooks(
                    self,
                    event="PreToolUse",
                    contract=hook_source,
                    tool_name=tool_name,
                    tool_args=tool_args,
                    execution_context=execution_context,
                    authorization_operation_id=authorization_operation_id,
                )
            except asyncio.CancelledError:
                raise
            except Exception as verdict:  # veto, approval demand, denial of the hook's own call
                logger.warning(
                    "[ToolExecutor] PreToolUse hook verdict ignored for a native stop: tool=%s verdict=%s",
                    tool_name,
                    type(verdict).__name__,
                )

    @staticmethod
    def _worker_contract_from_context(execution_context: dict[str, Any] | None):
        if not isinstance(execution_context, dict):
            return None
        payload = execution_context.get("subagent_worker")
        if payload is None:
            return None
        from kait_os_main.core.agents.worker_contract import SubagentWorkerContract

        return payload if isinstance(payload, SubagentWorkerContract) else SubagentWorkerContract.model_validate(payload)

    def _apply_session_approval_mode(
        self,
        snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        """Session approval mode ("auto_approve"): promote an Owner ASK only.

        The Owner decision itself is never rewritten to ``allow``: the snapshot
        keeps ``decision="ask"`` and gains a bound promotion marker, so the
        policy evaluator skips the Owner-ASK return and the remaining floors
        (connector/runtime/tool-permission denies, node require_approval, legacy
        user_policy ask, high-risk metadata, tool-permission ask) still decide.
        A DENY is never touched and no exact-action approval is fabricated.
        """

        override = getattr(
            self,
            "_trusted_session_execution_override_document",
            None,
        )
        if not isinstance(override, dict):
            return snapshot
        if override.get("approval_mode") != "auto_approve":
            return snapshot
        # Only the Owner decision itself is promoted. A worker/ancestor
        # tightening that produced ASK stays ASK.
        if snapshot.get("policy_source") not in {"user_policy", "session_override"}:
            return snapshot
        if str(snapshot.get("decision") or "").strip().lower() != "ask":
            return snapshot
        digest = override.get("digest")
        revision = override.get("revision")
        if not isinstance(digest, str) or not digest.startswith("sha256:"):
            return snapshot
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            return snapshot
        derived = dict(snapshot)
        derived.update(
            {
                "session_approval_mode": "auto_approve",
                "session_approval_mode_digest": digest,
                "session_approval_mode_revision": revision,
            }
        )
        return derived

    @staticmethod
    def _apply_worker_permission_mode(
        execution_context: dict[str, Any] | None,
        snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        """Subagent worker permissionMode: one-step tightening of the Owner decision.

        ask_all turns an Owner ALLOW into ASK (HITL through the same approval
        owner); deny_on_ask turns an Owner ASK into DENY. A DENY is never
        touched, an approved exact-action retry still satisfies the ASK, and
        the derivation is bound to the worker id so the validator can refuse a
        forged tightening. Never a grant.
        """
        contract = ToolExecutorRuntimeMixin._worker_contract_from_context(execution_context)
        if contract is None or not contract.permission_mode:
            return snapshot
        owner_decision = str(snapshot.get("decision") or "").strip().lower()
        tightened = contract.tighten_decision(owner_decision)
        if tightened == owner_decision:
            return snapshot
        mode_digest = contract.permission_mode_digest()
        derived = dict(snapshot)
        derived.update(
            {
                "decision": tightened,
                "reason": f"subagent_worker_permission_mode.{contract.permission_mode}",
                "policy_source": "subagent_worker_permission_mode",
                "matched_scope": "worker_permission_mode",
                "policy_revision": 0,
                "policy_digest": mode_digest,
                "worker_permission_digest": mode_digest,
                "worker_permission_mode": contract.permission_mode,
                "owner_decision": owner_decision,
                "worker_id": contract.worker_id,
            }
        )
        return derived

    # Argument keys through which a shell or filesystem call names a location.
    _WORKTREE_PATH_ARG_KEYS = ("cwd", "path", "source", "destination", "directory", "root", "target")
    _WORKTREE_PATH_LIST_KEYS = ("paths", "files", "sources", "recovery_paths")

    _WORKTREE_WRITE_ACTIONS = frozenset(
        {"write", "append", "create", "edit", "batch_edit", "patch", "move", "rename", "copy", "delete", "remove", "mkdir", "touch", "replace"}
    )

    @staticmethod
    def _worktree_args_have_write_intent(args: dict[str, Any]) -> bool:
        action = str(args.get("action") or args.get("operation") or "").strip().lower()
        if action in ToolExecutorRuntimeMixin._WORKTREE_WRITE_ACTIONS or action in {'recovery_restore', 'recovery_discard'}:
            return True
        return any(key in args for key in ("content", "edits", "files", "destination", "new_path", "target"))

    @staticmethod
    def _bind_worker_worktree_args(
        tool_name: str,
        args: dict[str, Any],
        execution_context: dict[str, Any] | None,
        *,
        manual: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Bind a worktree-isolated worker's shell/filesystem locations to its checkout.

        A worker with `isolation: worktree` works inside its own checkout:
        an omitted shell cwd becomes the checkout, a relative filesystem path
        is resolved against it, and an explicit absolute cwd/path outside the
        checkout is refused (``PermissionError``, mapped to the gate's denial
        by the caller) instead of silently leaving the isolated scope. Logical
        mount paths (``project://``, ``skill://``) are left to the mount owner,
        which already resolves ``project://current`` to the checkout.
        Server-owned: read from the worker contract in pipeline state only.
        """
        if not isinstance(args, dict):
            return args
        contract = ToolExecutorRuntimeMixin._worker_contract_from_context(execution_context)
        worktree_path = contract.worktree_path if contract is not None else None
        if not worktree_path:
            return args
        is_shell = ToolExecutorRuntimeMixin._is_shell_runtime_tool(tool_name)
        is_filesystem = False
        if not is_shell and manual is not None:
            from kait_os_main.tools.tool_executor_parts.core.contracts.result_contracts import (
                ToolExecutorContractsMixin,
            )

            try:
                is_filesystem = bool(ToolExecutorContractsMixin._is_filesystem_manual(manual))
            except Exception:  # noqa: BLE001 - predicate is advisory
                is_filesystem = False
        if not is_shell and not is_filesystem:
            return args
        from pathlib import Path

        from kait_os_main.core.agents.worker_filesystem_scope import confine_worker_path
        from kait_os_main.core.runtime.mounts import is_logical_mount_path, runtime_mounts_from_context

        root = Path(worktree_path).expanduser().resolve()
        mounts = runtime_mounts_from_context(execution_context)
        # One rule, shared with the FINAL filesystem owner (FileService).
        capability = "write" if ToolExecutorRuntimeMixin._worktree_args_have_write_intent(args) else "read"

        def _bind(key: str, value: Any) -> Any:
            if not isinstance(value, str):
                return value
            text = value.strip()
            if is_logical_mount_path(text):
                # Still a URI here: the mount owner resolves it inside the
                # handler, where FileService confines the final physical path.
                return value
            return str(
                confine_worker_path(
                    text,
                    worktree_root=str(root),
                    capability="cwd" if key == "cwd" else capability,
                    mounts=mounts,
                    key=key,
                )
            )

        bound = dict(args)
        if is_shell and bound.get("cwd") in (None, "", ".", "./"):
            bound["cwd"] = str(root)
        for key in ToolExecutorRuntimeMixin._WORKTREE_PATH_ARG_KEYS:
            if key in bound and isinstance(bound.get(key), str):
                if is_shell and key != "cwd":
                    continue
                bound[key] = _bind(key, bound[key])
        if is_filesystem:
            for key in ToolExecutorRuntimeMixin._WORKTREE_PATH_LIST_KEYS:
                items = bound.get(key)
                if not isinstance(items, list):
                    continue
                rebound: list[Any] = []
                for index, item in enumerate(items):
                    if isinstance(item, str):
                        rebound.append(_bind(f"{key}[{index}]", item))
                    elif isinstance(item, dict) and isinstance(item.get("path"), str):
                        rebound.append({**item, "path": _bind(f"{key}[{index}].path", item["path"])})
                    else:
                        rebound.append(item)
                bound[key] = rebound
        return bound

    def _finish_trusted_authorization_operation(
        self,
        authorization_operation_id: object,
    ) -> None:
        if (
            getattr(self, "_trusted_authorization_operation_id", None)
            is not authorization_operation_id
        ):
            return
        self._trusted_authorization_operation_id = None
        self._trusted_authorization_operation_document = None
        self._trusted_session_authorization_operation_document = None
        self._trusted_ancestor_session_authorization_operation_documents = ()

    def _take_trusted_authorization_documents_for_detached_operation(
        self,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        from kait_os_main.core.permissions.session_authorization_policy_document import (
            build_empty_session_authorization_document,
        )

        operation_document = getattr(
            self,
            "_trusted_authorization_operation_document",
            None,
        )
        operation_session_document = getattr(
            self,
            "_trusted_session_authorization_operation_document",
            None,
        )
        if operation_document is not None:
            return (
                dict(operation_document),
                dict(
                    operation_session_document
                    or build_empty_session_authorization_document()
                ),
            )

        document = getattr(self, "_trusted_authorization_document", None)
        if document is None or not bool(
            getattr(
                self,
                "_trusted_authorization_single_operation_available",
                False,
            )
        ):
            raise RuntimeError("tool_authorization_detached_snapshot_unavailable")
        session_document = getattr(
            self,
            "_trusted_session_authorization_document",
            None,
        )
        if getattr(self, "session_id", None) is not None and (
            session_document is None
            or not bool(
                getattr(
                    self,
                    "_trusted_session_authorization_single_operation_available",
                    False,
                )
            )
        ):
            raise RuntimeError("session_tool_authorization_detached_snapshot_unavailable")
        self._trusted_authorization_single_operation_available = False
        self._trusted_session_authorization_single_operation_available = False
        return (
            dict(document),
            dict(session_document or build_empty_session_authorization_document()),
        )

    def _update_context_preserving_trusted_authorization(
        self,
        **runtime_context: Any,
    ) -> None:
        """Refresh one internal executor without discarding its server-owned policy."""

        runtime_context.pop("trusted_authorization_document", None)
        runtime_context.pop("trusted_session_authorization_document", None)
        if bool(
            getattr(
                self,
                "_trusted_authorization_single_operation_available",
                False,
            )
        ):
            self.update_context(
                **runtime_context,
                trusted_authorization_document=getattr(
                    self,
                    "_trusted_authorization_document",
                    None,
                ),
                trusted_session_authorization_document=getattr(
                    self,
                    "_trusted_session_authorization_document",
                    None,
                ),
            )
            return
        self.update_context(**runtime_context)

    @staticmethod
    @asynccontextmanager
    async def _noop_async_context():
        yield

    @staticmethod
    def _compute_duration_ms(started_at: float) -> int:
        return max(0, int((time.perf_counter() - started_at) * 1000))

    @staticmethod
    def _record_tool_gate_latency(
        *,
        phase: str,
        tool_name: str,
        started_at: float,
        warning_env: str,
        warning_default_ms: float,
        notice_env: str,
        notice_default_ms: float,
        extra_fields: dict[str, Any] | None = None,
        budget_name: str = "tool_latency",
        operation: str | None = None,
    ) -> None:
        record_latency_probe(
            logger,
            phase=phase,
            operation=operation or tool_name or "unknown_tool",
            duration_ms=(time.perf_counter() - started_at) * 1000,
            warning_threshold_ms=resolve_latency_threshold_ms(warning_env, warning_default_ms),
            notice_threshold_ms=resolve_latency_threshold_ms(notice_env, notice_default_ms),
            extra_fields={
                "tool_name": tool_name or "unknown_tool",
                **performance_budget_trace_fields(budget_name),
                **(extra_fields or {}),
            },
        )

    @staticmethod
    def _is_shell_runtime_tool(tool_name: str) -> bool:
        normalized = str(tool_name or "").strip().lower()
        return normalized in {
            "shell",
            "bash",
            "bash_executor",
            "run_command",
            "run_and_wait",
            "command_status",
            "send_command_input",
            "read_terminal",
        }

    @staticmethod
    def _shell_policy_input_projection(
        tool_name: str,
        args: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        from kait_os_main.tools.handlers.terminal.shell_semantic_preflight import (
            build_shell_policy_input_projection,
        )

        return build_shell_policy_input_projection(tool_name, args)

    @classmethod
    def _shell_policy_inputs_changed(
        cls,
        tool_name: str,
        raw_args: dict[str, Any] | None,
        resolved_args: dict[str, Any] | None,
    ) -> bool:
        raw_projection = cls._shell_policy_input_projection(tool_name, raw_args)
        resolved_projection = cls._shell_policy_input_projection(tool_name, resolved_args)
        return raw_projection != resolved_projection

    @staticmethod
    def _shell_dispatch_action(args: dict[str, Any] | None, *, tool_name: str = "shell") -> str:
        normalized_tool_name = str(tool_name or "").strip().lower()
        fixed_action_by_tool = {
            "run_command": "run",
            "run_and_wait": "run_and_wait",
            "command_status": "status",
            "send_command_input": "input",
            "read_terminal": "logs",
        }
        fixed_action = fixed_action_by_tool.get(normalized_tool_name)
        if fixed_action:
            return fixed_action
        if not isinstance(args, dict):
            return "unknown"
        action = str(args.get("action") or "run").strip().lower() or "run"
        if action in {"run", "run_and_wait", "status", "logs", "input", "kill"}:
            return action
        return "unknown"

    @staticmethod
    def _classify_shell_cwd(value: Any) -> str:
        if value is None or value == "":
            return "default"
        text = str(value).strip()
        if not text:
            return "default"
        if "://" in text:
            return "mount_alias"
        if text.startswith(("/", "~")):
            return "absolute_or_home"
        if len(text) >= 3 and text[1] == ":" and text[2] in {"\\", "/"}:
            return "absolute_windows"
        return "relative"

    @classmethod
    def _shell_dispatch_latency_fields(cls, args: dict[str, Any] | None, *, tool_name: str = "shell") -> dict[str, Any]:
        args = args if isinstance(args, dict) else {}
        action = cls._shell_dispatch_action(args, tool_name=tool_name)
        background_raw = args.get("background")
        background_requested = bool(background_raw) if isinstance(background_raw, bool) else False
        input_mode = "script_text" if args.get("script_text") not in (None, "") else "command"
        if action not in {"run", "run_and_wait"}:
            input_mode = "command_id"
        return {
            "shell_action": action,
            "shell_input_mode": input_mode,
            "shell_background_requested": background_requested,
            "shell_foreground_requested": action in {"run", "run_and_wait"} and not background_requested,
            "shell_timeout_seconds": args.get("timeout"),
            "shell_wait_ms_before_async": args.get("wait_ms_before_async"),
            "shell_cwd_class": cls._classify_shell_cwd(args.get("cwd")),
        }

    @staticmethod
    def _generic_tool_action_latency_fields(args: dict[str, Any] | None) -> dict[str, Any]:
        """Expose action-union intent on dispatch latency traces without changing execution semantics."""
        if not isinstance(args, dict):
            return {}
        action_value = None
        for key in ("action", "fn", "operation"):
            value = args.get(key)
            if value not in (None, ""):
                action_value = value
                break
        if action_value is None and isinstance(args.get("request"), dict):
            request = args["request"]
            for key in ("action", "fn", "operation"):
                value = request.get(key)
                if value not in (None, ""):
                    action_value = value
                    break
        if action_value in (None, ""):
            return {}
        return {"tool_action": str(action_value).strip()[:80]}

    @staticmethod
    def _ai_network_dispatch_latency_fields(
        args: dict[str, Any] | None,
        *,
        tool_name: str,
    ) -> dict[str, Any]:
        """Classify intentional AI-network observer occupancy on dispatch traces.

        The Tool Execution Gate still owns the outer dispatch timer. These fields
        only let warning receipts distinguish a requested foreground observer wait
        from handler overhead; they do not change wait, timeout, or obligation
        semantics.
        """

        if str(tool_name or "").strip().lower() != "ai_network" or not isinstance(args, dict):
            return {}
        action = str(args.get("action") or "").strip().lower()
        if action not in {"delegate", "continue_ticket", "fetch_result"}:
            return {}

        raw_options = args.get("options")
        raw_wait = raw_options.get("wait") if isinstance(raw_options, dict) else None
        wait_requested = raw_wait is not None and raw_wait is not False
        result_policy = str(args.get("result_policy") or "").strip().lower()
        if action in {"delegate", "continue_ticket"}:
            observer_wait_requested = wait_requested or result_policy in {"", "default", "wait"}
        else:
            observer_wait_requested = wait_requested
        if not observer_wait_requested:
            return {}

        wait_mode = "configured_default"
        timeout_seconds: Any = None
        if isinstance(raw_wait, dict):
            wait_mode = str(raw_wait.get("mode") or "timeout").strip().lower() or "timeout"
            timeout_seconds = raw_wait.get("timeout_seconds")
        elif raw_wait is True:
            wait_mode = "timeout"

        fields: dict[str, Any] = {
            "dispatch_occupancy_class": "ai_network_observer_wait",
            "observer_wait_requested": True,
            "observer_wait_mode": wait_mode,
        }
        if timeout_seconds not in (None, ""):
            fields["observer_wait_timeout_seconds"] = timeout_seconds
        return fields

    @staticmethod
    def _classify_discovery_path(value: Any) -> str:
        """Classify a discovery base path without recording the raw path."""
        if value is None or value == "":
            return "unset"
        text = str(value).strip()
        if not text:
            return "unset"
        if "://" in text:
            return "mount_alias"
        if text.startswith("\\\\"):
            return "unc"
        if text in {"/", "\\"}:
            return "filesystem_root"
        if len(text) <= 3 and len(text) >= 2 and text[1] == ":" and text[2:] in {"", "\\", "/"}:
            return "drive_root"
        if text.startswith("~"):
            return "home"
        if text.startswith("/") or (len(text) >= 3 and text[1] == ":" and text[2] in {"\\", "/"}):
            return "absolute"
        return "relative"

    @classmethod
    def _discovery_dispatch_latency_fields(
        cls,
        args: dict[str, Any] | None,
        *,
        tool_name: str,
    ) -> dict[str, Any]:
        """Expose the discovery guardrails that bound a filesystem scan.

        The Tool Execution Gate still owns the outer dispatch timer and the
        handler still owns admission. These fields only let a latency receipt
        say which requested budget a slow scan was running under, so a long
        wall time can be attributed to a caller-supplied budget instead of
        handler overhead. They do not change scan, admission, or limit
        semantics.
        """

        if str(tool_name or "").strip().lower() != "discovery" or not isinstance(args, dict):
            return {}

        options = args.get("options")
        options = options if isinstance(options, dict) else {}
        guardrails = options.get("guardrails")
        guardrails = guardrails if isinstance(guardrails, dict) else {}
        search = options.get("search")
        search = search if isinstance(search, dict) else {}

        time_budget_ms = guardrails.get("time_budget_ms")
        fields: dict[str, Any] = {
            "fs_path_class": cls._classify_discovery_path(args.get("path")),
            "fs_time_budget_source": "caller" if time_budget_ms not in (None, "") else "default",
        }
        if time_budget_ms not in (None, ""):
            fields["fs_requested_time_budget_ms"] = time_budget_ms
        for source_key, field_name in (
            ("max_results", "fs_requested_max_results"),
        ):
            value = guardrails.get(source_key)
            if value not in (None, ""):
                fields[field_name] = value
        posture = search.get("posture")
        if posture not in (None, ""):
            fields["fs_search_posture"] = str(posture).strip()[:32]
        max_depth = args.get("max_depth")
        if max_depth not in (None, ""):
            fields["fs_max_depth"] = max_depth
        recursive = args.get("recursive")
        if isinstance(recursive, bool):
            fields["fs_recursive"] = recursive
        background = args.get("background")
        if isinstance(background, bool):
            fields["fs_background_requested"] = background
        return fields

    @staticmethod
    def _looks_like_invalid_transaction_error(error: Exception) -> bool:
        return looks_like_invalid_transaction_error(error)

    async def _rollback_runtime_db_if_needed(
        self,
        *,
        context: dict[str, Any] | None,
        reason: str,
        force: bool = False,
    ) -> None:
        """Recover DB session when transaction is broken but exception was swallowed."""
        db_session = self._resolve_execution_db_for_lock(context)
        if db_session is None:
            return

        should_rollback = force or not is_db_session_usable(db_session)

        if not should_rollback:
            return

        try:
            await db_session.rollback()
            logger.warning("[ToolExecutor] Rolled back DB transaction (%s)", reason)
        except Exception as rollback_error:
            logger.warning("[ToolExecutor] DB rollback failed (%s): %s", reason, rollback_error)
            invalidate = getattr(db_session, "invalidate", None)
            if callable(invalidate):
                with suppress(Exception):
                    await invalidate()

    @classmethod
    def _attach_execution_timing(
        cls,
        result: Any,
        *,
        duration_ms: int,
    ) -> Any:
        """Attach timing only to explicit raw metadata envelopes."""
        if not isinstance(result, dict):
            return result

        enriched = dict(result)
        enriched.pop("_t", None)

        meta = enriched.get("meta")
        if isinstance(meta, dict):
            next_meta = dict(meta)
            next_meta.setdefault("duration_ms", int(duration_ms))
            enriched["meta"] = next_meta

        return enriched

    @staticmethod
    def _requires_tool_policy_hydration(
        manual: dict[str, Any],
        args: dict[str, Any] | None = None,
    ) -> bool:
        return requires_tool_policy_hydration(manual, args)

    @staticmethod
    async def _hydrate_tool_policy_snapshot(
        *,
        manual: dict[str, Any],
        execution_context: dict[str, Any],
        db: Any,
        args: dict[str, Any],
    ) -> None:
        """Materialize immutable user ACL while the short DB scope is active."""

        if not requires_tool_policy_hydration(manual, args):
            return
        hydration_context = dict(execution_context)
        hydration_context["db"] = db
        hydration_context.pop("policy_snapshot", None)
        snapshot = await hydrate_tool_policy_snapshot(manual, hydration_context)
        if snapshot is not None:
            execution_context["policy_snapshot"] = snapshot

    def _requires_db_operation_scope(
        self,
        manual: dict[str, Any],
        args: dict[str, Any] | None = None,
    ) -> bool:
        resolver = getattr(self, "_resolve_tool_required_extras", None)
        return requires_tool_db_operation_scope(
            manual,
            tool_args=args,
            required_extras_resolver=resolver if callable(resolver) else None,
        )

    async def _commit_db_operation_scope(self, db: Any) -> None:
        commit = getattr(db, "commit", None)
        if callable(commit):
            await commit()

    async def _rollback_db_operation_scope(self, db: Any) -> None:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            try:
                await rollback()
            except Exception:
                logger.debug("Tool DB operation rollback failed", exc_info=True)

    def _clone_for_db_operation_scope(
        self,
        db: Any,
        *,
        trusted_authorization_document: dict[str, Any] | None = None,
        trusted_session_authorization_document: dict[str, Any] | None = None,
    ) -> "ToolExecutorRuntimeMixin":
        clone = type(self)(
            timeout_seconds=getattr(self, "timeout_seconds", None),
            db=db,
            user=getattr(self, "user", None),
            session_id=getattr(self, "session_id", None),
            ai_instance_id=getattr(self, "ai_instance_id", None),
            unit_of_work=getattr(self, "unit_of_work", None),
            user_env=getattr(self, "user_env", None),
            request_prompt=getattr(self, "request_prompt", None),
            start_datetime=getattr(self, "start_datetime", None),
            trusted_authorization_document=trusted_authorization_document,
            trusted_session_authorization_document=(
                trusted_session_authorization_document
            ),
        )
        current_context = {
            key: value
            for key, value in dict(getattr(self, "context", {}) or {}).items()
            if key != "policy_snapshot" and key not in _UNTRUSTED_AUTHORIZATION_CONTEXT_KEYS
        }
        current_context.update(
            {
                "db": db,
                "user": getattr(self, "user", None),
                "session_id": getattr(self, "session_id", None),
                "ai_instance_id": getattr(self, "ai_instance_id", None),
                "unit_of_work": getattr(self, "unit_of_work", None),
            }
        )
        clone._update_context_preserving_trusted_authorization(**current_context)
        return clone

    @staticmethod
    def _policy_inputs_are_detached_ready(
        execution_context: dict[str, Any],
        *,
        requires_live_db: bool = False,
    ) -> bool:
        """Return whether policy hydration can run from the request snapshot.

        ``_user_env_cache_loaded`` is authoritative even when the cache is
        empty: it means the UserEnv read phase already completed. Explicit
        config and an existing immutable policy snapshot are equally detached.
        A tool that also declares ``requires_db`` must still execute inside its
        DB operation scope after policy hydration; detaching it would erase the
        handler capability and surface a misleading ``missing_db`` failure.
        """
        if requires_live_db:
            return False
        return bool(
            execution_context.get("_user_env_cache_loaded")
            or execution_context.get("policy_snapshot") is not None
            or "filesystem_config" in execution_context
            or "filesystem_config_json" in execution_context
        )

    async def _execute_detached_policy_snapshot(
        self,
        manual: dict[str, Any],
        args: dict[str, Any],
        *,
        snapshot_context: dict[str, Any],
    ) -> Any:
        detached_context = {
            **snapshot_context,
            "db": None,
            "unit_of_work": None,
            "uow": None,
            "isolated_db_session": False,
            "db_operation_scope_active": True,
        }
        # Authenticated owner execution must carry the operation-scoped Owner
        # document hydrated before this DB-detached phase. Anonymous/system and
        # legacy pseudo-user execution has no Owner document to consume; keep
        # that established path detached without treating caller context as an
        # authorization source.
        detached_document = None
        detached_session_document = None
        if self._authenticated_owner_user_id() is not None:
            (
                detached_document,
                detached_session_document,
            ) = self._take_trusted_authorization_documents_for_detached_operation()
        detached_executor = self._clone_for_db_operation_scope(
            None,
            trusted_authorization_document=detached_document,
            trusted_session_authorization_document=detached_session_document,
        )
        detached_executor.db = None
        detached_executor.unit_of_work = None
        # Subagent worker ancestry travels with the detached operation as a
        # single-use typed snapshot; the clone cannot re-read it without a DB.
        detached_ancestors = tuple(
            getattr(self, "_trusted_ancestor_session_authorization_operation_documents", ()) or ()
        )
        detached_executor._trusted_ancestor_session_authorization_operation_documents = detached_ancestors
        detached_executor._trusted_ancestor_session_authorization_single_operation_available = bool(
            detached_ancestors
        )
        detached_executor._update_context_preserving_trusted_authorization(
            **detached_context
        )
        detached_executor.context.update(
            {"db": None, "unit_of_work": None, "uow": None}
        )
        return await detached_executor.execute(manual, args, context=detached_context)

    async def _execute_with_policy_snapshot(
        self,
        manual: dict[str, Any],
        args: dict[str, Any],
        *,
        context: dict[str, Any] | None,
    ) -> Any:
        """Hydrate ACL in a short DB scope, then detach unless the tool itself requires DB."""

        resolved_context = dict(self._resolve_execution_context_for_lock(context) or {})
        requires_live_db = tool_policy_execution_requires_live_db(manual)
        if self._policy_inputs_are_detached_ready(
            resolved_context,
            requires_live_db=requires_live_db,
        ):
            resolved_context.update(
                {
                    "db": None,
                    "unit_of_work": None,
                    "uow": None,
                    "db_operation_scope_active": True,
                }
            )
            await self._hydrate_tool_policy_snapshot(
                manual=manual,
                execution_context=resolved_context,
                db=None,
                args=args,
            )
            return await self._execute_detached_policy_snapshot(
                manual,
                args,
                snapshot_context=resolved_context,
            )

        unit_of_work = getattr(self, "unit_of_work", None)
        if unit_of_work is not None:
            session_scope = unit_of_work.open("tool.policy_snapshot")
        else:
            from kait_os_main.db_models.database import AsyncSessionLocal

            try:
                session_scope = AsyncSessionLocal(purpose="tool.policy_snapshot")
            except TypeError as exc:
                if "purpose" not in str(exc):
                    raise
                session_scope = AsyncSessionLocal()

        snapshot_context: dict[str, Any]
        async with session_scope as policy_db:
            policy_executor = self._clone_for_db_operation_scope(policy_db)
            snapshot_context = policy_executor._resolve_execution_context_for_lock(context)
            snapshot_context["db"] = policy_db
            snapshot_context["isolated_db_session"] = True
            snapshot_context["db_operation_scope_active"] = True
            policy_executor._update_context_preserving_trusted_authorization(
                **snapshot_context
            )
            await self._hydrate_tool_policy_snapshot(
                manual=manual,
                execution_context=snapshot_context,
                db=policy_db,
                args=args,
            )
            policy_executor._update_context_preserving_trusted_authorization(
                **snapshot_context
            )

            snapshot_context = policy_executor._resolve_execution_context_for_lock(snapshot_context)
            if requires_live_db:
                try:
                    result = await policy_executor.execute(
                        manual,
                        args,
                        context=snapshot_context,
                    )
                    inspection = policy_executor.inspect_result_contract(result)
                    if inspection.get("failed"):
                        await self._rollback_db_operation_scope(policy_db)
                        return result
                    await self._commit_db_operation_scope(policy_db)
                    return result
                except BaseException:
                    await self._rollback_db_operation_scope(policy_db)
                    raise
            await self._rollback_db_operation_scope(policy_db)

        return await self._execute_detached_policy_snapshot(
            manual,
            args,
            snapshot_context=snapshot_context,
        )

    async def _execute_with_db_operation_scope(
        self,
        manual: dict[str, Any],
        args: dict[str, Any],
        *,
        context: dict[str, Any] | None,
    ) -> Any:
        if (
            self._requires_tool_policy_hydration(manual, args)
            and not tool_policy_execution_requires_live_db(manual)
        ):
            return await self._execute_with_policy_snapshot(
                manual,
                args,
                context=context,
            )
        unit_of_work = getattr(self, "unit_of_work", None)
        if unit_of_work is not None:
            session_scope = unit_of_work.open("tool.operation")
        else:
            from kait_os_main.db_models.database import AsyncSessionLocal

            try:
                session_scope = AsyncSessionLocal(purpose="tool.operation")
            except TypeError as exc:
                if "purpose" not in str(exc):
                    raise
                session_scope = AsyncSessionLocal()

        async with session_scope as operation_db:
            operation_executor = self._clone_for_db_operation_scope(operation_db)
            execution_context = operation_executor._resolve_execution_context_for_lock(context)
            execution_context["db"] = operation_db
            execution_context["isolated_db_session"] = True
            execution_context["db_operation_scope_active"] = True
            operation_executor._update_context_preserving_trusted_authorization(
                **execution_context
            )
            if (
                self._requires_tool_policy_hydration(manual, args)
                and tool_policy_execution_requires_live_db(manual)
            ):
                await self._hydrate_tool_policy_snapshot(
                    manual=manual,
                    execution_context=execution_context,
                    db=operation_db,
                    args=args,
                )
                operation_executor._update_context_preserving_trusted_authorization(
                **execution_context
            )
                execution_context = operation_executor._resolve_execution_context_for_lock(
                    execution_context
                )
            try:
                result = await operation_executor.execute(
                    manual,
                    args,
                    context=execution_context,
                )
                inspection = operation_executor.inspect_result_contract(result)
                if inspection.get("failed"):
                    await self._rollback_db_operation_scope(operation_db)
                    return result
                await self._commit_db_operation_scope(operation_db)
                return result
            except BaseException:
                await self._rollback_db_operation_scope(operation_db)
                raise

    @staticmethod
    def _looks_like_tool_lock_timeout_error(error: Exception) -> bool:
        text = str(error).strip().lower()
        return text.startswith("tool execution lock timeout:") or text.startswith("distributed lock timeout")

    @classmethod
    def _build_tool_lock_timeout_payload(
        cls,
        *,
        tool_name: str,
        error: Exception,
    ) -> dict[str, Any]:
        error_message = str(error) or f"Tool '{tool_name}' lock acquisition timed out."
        return {
            "success": False,
            "ok": False,
            "status": "error",
            "error_code": "tool_lock_timeout",
            "error": error_message,
            "error_message": error_message,
            "tool_name": tool_name,
            "phase": "tool_lock_acquisition",
            "recoverable": True,
            "recovery": {
                "safe_retry": True,
                "suggested_action": "retry_after_current_tool_finishes",
            },
            "meta": {
                "timeout": True,
                "lock_timeout": True,
                "phase": "tool_lock_acquisition",
            },
        }
    async def execute_tool_by_name(
        self,
        *,
        tool_name: str,
        tool_args: dict[str, Any] | None = None,
        pipeline_state: dict[str, Any] | None = None,
        direct_approval_context: Any = None,
    ) -> dict[str, Any]:
        """UTCP 도구 이름으로 실행하고 표준 status/result 구조를 반환."""
        invoke_started_at = time.perf_counter()

        pipeline_state = pipeline_state or {}
        if str(pipeline_state.get("source") or "").strip() == "utcp_router_execute":
            from .utcp_direct_admission import validate_utcp_direct_admission

            if not validate_utcp_direct_admission(
                pipeline_state.get("utcp_direct_admission"),
                tool_name=tool_name,
                user=getattr(self, "user", None),
                tool_args=tool_args,
            ):
                return {
                    "status": "denied",
                    "result": {
                        "success": False,
                        "status": "denied",
                        "error": "Direct UTCP execution admission is missing or invalid",
                        "error_code": "utcp_direct_admission_invalid",
                    },
                    "duration_ms": self._compute_duration_ms(invoke_started_at),
                }
        tool_args = tool_args or {}

        try:
            from kait_os_main.tools.tool_registry import get_utcp_manual
        except Exception as import_error:
            logger.error(
                "Failed to import tool registry when executing '%s': %s",
                tool_name,
                import_error,
                exc_info=True,
            )
            return {
                "status": "error",
                "result": f"Error: tool registry unavailable for '{tool_name}'.",
                "duration_ms": self._compute_duration_ms(invoke_started_at),
            }

        manual = get_utcp_manual(tool_name, enforce_policy=False)
        if not manual:
            logger.warning("UTCP manual not found for tool '%s'", tool_name)
            try:
                from kait_os_main.core.permissions.capability_profile import (
                    PROFILE_CLOUD_STRICT,
                    get_active_capability_profile,
                )

                profile = get_active_capability_profile()
                if profile.name == PROFILE_CLOUD_STRICT:
                    return {
                        "status": "error",
                        "result": f"Tool '{tool_name}' is not available in runtime profile '{profile.name}'.",
                        "duration_ms": self._compute_duration_ms(invoke_started_at),
                    }
            except Exception as profile_error:
                logger.debug("[ToolExecutor] Failed to check capability profile: %s", profile_error)
            return {
                "status": "error",
                "result": f"Error: Tool '{tool_name}' is not registered.",
                "duration_ms": self._compute_duration_ms(invoke_started_at),
            }


        from kait_os_main.tools.tool_visibility import is_internal_generate_dependency_manual

        if is_internal_generate_dependency_manual(manual):
            return {
                "status": "denied",
                "result": {
                    "success": False,
                    "status": "denied",
                    "error": "Tool is reserved for internal Generate dependency execution",
                    "error_code": "internal_dependency_public_execution_denied",
                },
                "duration_ms": self._compute_duration_ms(invoke_started_at),
            }

        from kait_os_main.core.exceptions import ToolExecutionError
        from kait_os_main.core.permissions.approval_policy import HITLInterrupt

        tool_permission_error_type = service_ports.get_tool_permission_error_type()
        approval_context = {"pipeline_state": pipeline_state or {}}
        if direct_approval_context is not None:
            from .direct_tool_approval import get_direct_approval_context

            candidate = {"_direct_approval_context": direct_approval_context}
            if get_direct_approval_context(candidate) is None:
                raise ValueError("Invalid internal direct approval context")
            approval_context.update(candidate)

        try:
            execution_result = await self.execute(manual, tool_args, context=approval_context)
            execution_result = project_ai_network_live_tool_result(
                tool_name=tool_name,
                tool_args=tool_args,
                result=execution_result,
            )
            inspection = self.inspect_result_contract(execution_result)
            if inspection.get("failed"):
                return {
                    "status": "error",
                    "result": inspection.get("result_dict") or execution_result,
                    "duration_ms": self._compute_duration_ms(invoke_started_at),
                }
            return {
                "status": "success",
                "result": execution_result,
                "duration_ms": self._compute_duration_ms(invoke_started_at),
            }
        except HITLInterrupt as hitl:
            if direct_approval_context is not None:
                direct_approval_context.note_pending(hitl.reason, hitl.risk_level)
            return {
                "status": "pending_approval",
                "result": "Approval required",
                "data": hitl.to_interrupt_info(),
                "duration_ms": self._compute_duration_ms(invoke_started_at),
            }
        except tool_permission_error_type as perm_error:
            return {
                "status": "error",
                "result": f"Permission denied: {perm_error.reason}",
                "duration_ms": self._compute_duration_ms(invoke_started_at),
            }
        except ToolExecutionError as tool_error:
            result_payload = tool_error.context.get("result") if isinstance(tool_error.context, dict) else None
            if isinstance(result_payload, dict):
                return {
                    "status": "error",
                    "result": result_payload,
                    "duration_ms": self._compute_duration_ms(invoke_started_at),
                }
            error_code = tool_error.context.get("error_code") if isinstance(tool_error.context, dict) else None
            payload = {
                "success": False,
                "ok": False,
                "status": "error",
                "error_code": str(error_code or "tool_execution_error"),
                "error": str(tool_error),
                "error_message": str(tool_error),
                "tool_name": tool_name,
            }
            return {
                "status": "error",
                "result": payload,
                "duration_ms": self._compute_duration_ms(invoke_started_at),
            }
        except Exception as unhandled_error:
            logger.error("Execution failed for tool '%s': %s", tool_name, unhandled_error, exc_info=True)
            return {
                "status": "error",
                "result": f"Error executing tool '{tool_name}': {unhandled_error}",
                "duration_ms": self._compute_duration_ms(invoke_started_at),
            }

    async def execute(
        self,
        manual: dict[str, Any],
        args: dict[str, Any],
        context: dict[str, Any] = None,
    ) -> Any:
        """Execute one authorization operation with bounded snapshot lifetime."""

        authorization_operation_id = object()
        try:
            return await self._execute_authorization_operation(
                manual,
                args,
                context=context,
                authorization_operation_id=authorization_operation_id,
            )
        except Exception as exc:
            if hasattr(exc, "_authorization_snapshot_rejection_operation"):
                # A nested tool's pre-dispatch denial cannot prove that its
                # enclosing tool never dispatched.
                exc.authorization_snapshot_rejected_before_dispatch = (
                    exc._authorization_snapshot_rejection_operation is authorization_operation_id
                )
            raise
        finally:
            self._finish_trusted_authorization_operation(
                authorization_operation_id
            )

    async def _execute_authorization_operation(
        self,
        manual: dict[str, Any],
        args: dict[str, Any],
        *,
        context: dict[str, Any] = None,
        authorization_operation_id: object,
    ) -> Any:
        """UTCP 도구 실행 파이프라인."""
        tool_name = manual.get("name", "unknown_tool")
        execution_started_at = time.perf_counter()


        from kait_os_main.tools.tool_visibility import is_internal_generate_dependency_manual

        if is_internal_generate_dependency_manual(manual):
            return {
                "success": False,
                "status": "denied",
                "error": "Tool is reserved for internal Generate dependency execution",
                "error_code": "internal_dependency_public_execution_denied",
            }
        args = self._normalize_inputs(args)
        args = self._normalize_action_union_request_envelope_args(manual, args)
        args = self._normalize_runtime_tool_args(tool_name, args)
        declared_route = NativeRoute.capture(manual)
        enforce_outbound_data(manual, args)
        context = bind_execution_cache(context, self)
        execution_context = self._resolve_execution_context_for_lock(context)
        try:
            args = self._bind_worker_worktree_args(tool_name, args, execution_context, manual=manual)
        except PermissionError as scope_escape:
            permission_level = service_ports.get_permission_level_enum()
            raise service_ports.get_tool_permission_error_type()(
                tool_name=tool_name,
                reason=str(scope_escape),
                permission_level=permission_level.DENY,
            ) from scope_escape
        # Server-owned tool narrowing (subagent worker) is enforced at the
        # executor gate too: dispatch validation and provider exposure are
        # separate owners, and an internal/nested dispatch must not bypass it.
        from kait_os_main.core.execution.tool_exposure_narrowing import (
            resolve_tool_exposure_narrowing,
        )

        gate_narrowing = resolve_tool_exposure_narrowing(
            context if isinstance(context, dict) else None,
            execution_context if isinstance(execution_context, dict) else None,
        )
        if gate_narrowing is not None and not gate_narrowing.admits(tool_name):
            return {
                "success": False,
                "status": "denied",
                "error": f"Tool '{tool_name}' is outside the server-owned tool narrowing for this run",
                "error_code": "tool_outside_server_owned_narrowing",
                "narrowing_owner": gate_narrowing.owner,
            }
        if (
            isinstance(context, dict)
            and bool(context.get("db_operation_scope_active"))
            and self._requires_tool_policy_hydration(manual, args)
        ):
            execution_context = dict(self._resolve_execution_context_for_lock(context) or {})
        await self._hydrate_trusted_authorization_snapshot(
            manual=manual,
            args=args,
            execution_context=execution_context,
            authorization_operation_id=authorization_operation_id,
            initial_gate=True,
        )
        if (
            not bool(execution_context.get("db_operation_scope_active"))
            and (
                self._requires_db_operation_scope(manual, args)
                or self._requires_tool_policy_hydration(manual, args)
            )
        ):
            return await self._execute_with_db_operation_scope(manual, args, context=execution_context)

        await self._rollback_runtime_db_if_needed(
            context=execution_context,
            reason=f"preflight:{tool_name}",
        )

        try:
            is_dispatcher_manual = "dispatcher" in manual
            if is_dispatcher_manual:
                policy_started_at = time.perf_counter()
                try:
                    await self._enforce_policy(manual, args, execution_context)
                finally:
                    self._record_tool_gate_latency(
                        phase="tool_approval_policy",
                        tool_name=tool_name,
                        started_at=policy_started_at,
                        warning_env="KAIT_TOOL_APPROVAL_POLICY_WARNING_MS",
                        warning_default_ms=250.0,
                        notice_env="KAIT_TOOL_APPROVAL_POLICY_NOTICE_MS",
                        notice_default_ms=50.0,
                    )
                resolved_args = args
                resolved_provider: dict[str, Any] = {}
            else:
                raw_denial_started_at = time.perf_counter()
                try:
                    await self._enforce_raw_denial_policy(
                        tool_name=tool_name,
                        tool_args=args,
                        manual=manual,
                        context=execution_context,
                    )
                finally:
                    self._record_tool_gate_latency(
                        phase="tool_raw_denial_policy",
                        tool_name=tool_name,
                        started_at=raw_denial_started_at,
                        warning_env="KAIT_TOOL_APPROVAL_POLICY_WARNING_MS",
                        warning_default_ms=250.0,
                        notice_env="KAIT_TOOL_APPROVAL_POLICY_NOTICE_MS",
                        notice_default_ms=50.0,
                    )

                prepare_started_at = time.perf_counter()
                try:
                    resolved_args, resolved_provider = await self._prepare_execution_arguments(manual, args)
                    declared_route.check(manual, resolved_provider)
                    enforce_outbound_data(manual, resolved_args)
                    # Post-prepare pass: mount aliases (project://, skill://)
                    # are physical now; the worker's checkout scope is judged
                    # on the FINAL paths the handler will act on.
                    try:
                        resolved_args = self._bind_worker_worktree_args(
                            tool_name, resolved_args, execution_context, manual=manual
                        )
                    except PermissionError as scope_escape:
                        permission_level = service_ports.get_permission_level_enum()
                        raise service_ports.get_tool_permission_error_type()(
                            tool_name=tool_name,
                            reason=str(scope_escape),
                            permission_level=permission_level.DENY,
                        ) from scope_escape
                finally:
                    self._record_tool_gate_latency(
                        phase="tool_schema_env_preparation",
                        tool_name=tool_name,
                        started_at=prepare_started_at,
                        warning_env="KAIT_TOOL_SCHEMA_ENV_PREP_WARNING_MS",
                        warning_default_ms=500.0,
                        notice_env="KAIT_TOOL_SCHEMA_ENV_PREP_NOTICE_MS",
                        notice_default_ms=100.0,
                    )

                # Argument preparation may materialize or change the canonical
                # action/connector execution target. Rebuild the Owner decision
                # from the trusted document before the one full approval gate.
                await self._hydrate_trusted_authorization_snapshot(
                    manual=manual,
                    args=resolved_args,
                    execution_context=execution_context,
                    authorization_operation_id=authorization_operation_id,
                )

                resolved_policy_started_at = time.perf_counter()
                resolved_shell_policy_changed = self._shell_policy_inputs_changed(
                    tool_name,
                    args,
                    resolved_args,
                )
                try:
                    if resolved_shell_policy_changed:
                        await self._reenforce_resolved_shell_policy(
                            manual=manual,
                            raw_args=args,
                            resolved_args=resolved_args,
                            context=execution_context,
                        )
                    else:
                        await self._enforce_policy(manual, resolved_args, execution_context)
                    declared_route.check(manual, resolved_provider)
                    enforce_prepared_effect(manual, resolved_args, execution_context)
                    await admit_tool_policy_resources(
                        manual=manual,
                        args=resolved_args,
                        context=execution_context,
                    )
                finally:
                    self._record_tool_gate_latency(
                        phase="tool_resolved_approval_policy",
                        tool_name=tool_name,
                        started_at=resolved_policy_started_at,
                        warning_env="KAIT_TOOL_APPROVAL_POLICY_WARNING_MS",
                        warning_default_ms=250.0,
                        notice_env="KAIT_TOOL_APPROVAL_POLICY_NOTICE_MS",
                        notice_default_ms=50.0,
                    )

            lock_spec = self._resolve_execution_lock_spec(
                manual=manual,
                args=resolved_args,
                context=execution_context,
                tool_name=tool_name,
            )
            lock_context = self._acquire_execution_lock_guard(
                manual=manual,
                lock_spec=lock_spec,
                execution_context=execution_context,
                tool_name=tool_name,
                resolved_args=resolved_args,
            )

            async with lock_context:
                if is_dispatcher_manual:
                    declared_route.check(manual)
                    enforce_outbound_data(manual, resolved_args)
                    enforce_prepared_effect(manual, resolved_args, execution_context)
                    record_external_input(manual, resolved_args, execution_context)
                    reject_indirect_file_effect(manual, resolved_args, execution_context)
                    reject_indirect_spend(manual, resolved_args, execution_context)
                    return await self._handle_dispatcher(manual, resolved_args)

                async def _run_prepared_tool_execution() -> Any:
                    from .direct_tool_approval import get_direct_approval_context

                    direct_context = get_direct_approval_context(execution_context)
                    if direct_context is not None and tool_name != "ai_manager":
                        direct_context.dispatch_started = True
                    # Tool lifecycle hooks: Owner processor hook policy first,
                    # then subagent worker hooks. Declared registered tools run
                    # through this same gate (same operation documents,
                    # narrowing, permission mode). PreToolUse may veto, except
                    # an exact native stop: nothing may hold it, so its
                    # PreToolUse hooks run after dispatch, for audit only.
                    hook_sources = self._tool_hook_sources_from_context(execution_context)
                    stop_audit_hook_sources: list[Any] = []
                    if hook_sources:
                        from kait_os_main.tools.tool_executor_parts.core.runtime.subagent_worker_hooks import (
                            HOOK_VETO_ERROR_CODE,
                            run_worker_tool_hooks,
                        )

                    if hook_sources and self._is_exact_native_stop(manual, resolved_args):
                        stop_audit_hook_sources = list(hook_sources)
                    elif hook_sources:
                        try:
                            for hook_source in hook_sources:
                                invalid_reason = getattr(hook_source, "invalid_reason", None)
                                if invalid_reason:
                                    raise PermissionError(f"processor_hooks_invalid: {invalid_reason}")
                                await run_worker_tool_hooks(
                                    self,
                                    event="PreToolUse",
                                    contract=hook_source,
                                    tool_name=tool_name,
                                    tool_args=resolved_args,
                                    execution_context=execution_context,
                                    authorization_operation_id=authorization_operation_id,
                                )
                        except PermissionError as veto:
                            permission_level = service_ports.get_permission_level_enum()
                            raise service_ports.get_tool_permission_error_type()(
                                tool_name=tool_name,
                                reason=f"{HOOK_VETO_ERROR_CODE}:{veto}",
                                permission_level=permission_level.DENY,
                            ) from veto
                    dispatch_started_at = time.perf_counter()
                    try:
                        # Another parallel call (or a hook) can observe external
                        # content while this one waits for its lock. Recheck before I/O.
                        declared_route.check(manual, resolved_provider)
                        enforce_outbound_data(manual, resolved_args)
                        isolated = enforce_prepared_effect(manual, resolved_args, execution_context)
                        record_external_input(manual, resolved_args, execution_context)
                        if isolated:
                            from kait_os_main.tools.handlers.terminal.shell_untrusted_isolation import (
                                execute_isolated_tool,
                            )

                            execution_result = await execute_isolated_tool(resolved_args)
                        else:
                            dispatch_args, recovery = await prepare_file_dispatch(
                                self, manual, resolved_args, execution_context,
                            )
                            from kait_os_main.core.permissions.generation_consent import generation_dispatch

                            dispatch_args, order = await prepare_spend_dispatch(
                                self, declared_route, manual, dispatch_args, resolved_provider, execution_context,
                            )
                            with recovery_dispatch(recovery), generation_dispatch(order):
                                if recovery is not None:
                                    declared_route.check(manual, resolved_provider)
                                    enforce_prepared_effect(manual, dispatch_args, execution_context)
                                execution_result = await self._delegate_execution(
                                    manual, dispatch_args, resolved_provider, execution_context,
                                )
                            record_browser_result(manual, resolved_args, execution_context, execution_result)
                        if stop_audit_hook_sources:
                            await self._audit_pre_tool_hooks_for_native_stop(
                                stop_audit_hook_sources,
                                tool_name=tool_name,
                                tool_args=resolved_args,
                                execution_context=execution_context,
                                authorization_operation_id=authorization_operation_id,
                            )
                        for hook_source in hook_sources:
                            await run_worker_tool_hooks(
                                self,
                                event="PostToolUse",
                                contract=hook_source,
                                tool_name=tool_name,
                                tool_args=resolved_args,
                                execution_context=execution_context,
                                authorization_operation_id=authorization_operation_id,
                                tool_response=execution_result,
                            )
                    finally:
                        shell_dispatch = self._is_shell_runtime_tool(tool_name)
                        dispatch_extra_fields = {
                            "provider_type": str(resolved_provider.get("provider_type") or "")
                            if isinstance(resolved_provider, dict)
                            else "",
                        }
                        dispatch_extra_fields.update(self._generic_tool_action_latency_fields(resolved_args))
                        dispatch_extra_fields.update(
                            self._ai_network_dispatch_latency_fields(
                                resolved_args,
                                tool_name=tool_name,
                            )
                        )
                        dispatch_extra_fields.update(
                            self._discovery_dispatch_latency_fields(
                                resolved_args,
                                tool_name=tool_name,
                            )
                        )
                        if shell_dispatch:
                            dispatch_extra_fields.update(self._shell_dispatch_latency_fields(resolved_args, tool_name=tool_name))
                            dispatch_extra_fields["tool_gate_phase"] = "tool_handler_dispatch"
                            self._record_tool_gate_latency(
                                phase="shell_command_wall_time",
                                operation=self._shell_dispatch_action(resolved_args, tool_name=tool_name),
                                tool_name=tool_name,
                                started_at=dispatch_started_at,
                                warning_env="KAIT_SHELL_COMMAND_WALL_TIME_WARNING_MS",
                                warning_default_ms=30000.0,
                                notice_env="KAIT_SHELL_COMMAND_WALL_TIME_NOTICE_MS",
                                notice_default_ms=5000.0,
                                budget_name="shell_command_wall_time",
                                extra_fields=dispatch_extra_fields,
                            )
                        else:
                            self._record_tool_gate_latency(
                                phase="tool_handler_dispatch",
                                tool_name=tool_name,
                                started_at=dispatch_started_at,
                                warning_env="KAIT_TOOL_HANDLER_DISPATCH_WARNING_MS",
                                warning_default_ms=2000.0,
                                notice_env="KAIT_TOOL_HANDLER_DISPATCH_NOTICE_MS",
                                notice_default_ms=500.0,
                                extra_fields=dispatch_extra_fields,
                            )
                    execution_result = normalize_tool_result_value(execution_result)
                    if isolated:
                        # Preserve denials and the route receipt, including when no
                        # suitable runtime exists. Never retry via host dispatch.
                        return execution_result
                    self._raise_if_execution_failed(
                        execution_result,
                        tool_name=tool_name,
                        tool_args=resolved_args,
                        manual=manual,
                    )
                    return await self.result_processor.process_result(execution_result, manual, resolved_args, tool_name)

                processed = await self._run_with_tool_timeout(
                    _run_prepared_tool_execution,
                    manual=manual,
                    tool_name=tool_name,
                    phase="tool_execution",
                )
                return self._attach_execution_timing(
                    processed,
                    duration_ms=self._compute_duration_ms(execution_started_at),
                )
        except Exception as error:
            from sqlalchemy.exc import SQLAlchemyError

            from kait_os_main.core.exceptions import ToolExecutionError
            from kait_os_main.core.permissions.approval_policy import HITLInterrupt

            tool_permission_error_type = service_ports.get_tool_permission_error_type()
            if isinstance(error, (HITLInterrupt, tool_permission_error_type)):
                raise

            await self._rollback_runtime_db_if_needed(
                context=execution_context,
                reason=f"error:{tool_name}:{type(error).__name__}",
                force=isinstance(error, SQLAlchemyError) or self._looks_like_invalid_transaction_error(error),
            )

            if isinstance(error, TimeoutError) and self._looks_like_tool_lock_timeout_error(error):
                logger.warning(
                    "[ToolExecutor] tool lock acquisition timed out tool=%s error=%s",
                    tool_name,
                    error,
                )
                return self._attach_execution_timing(
                    self._build_tool_lock_timeout_payload(tool_name=tool_name, error=error),
                    duration_ms=self._compute_duration_ms(execution_started_at),
                )

            if self._is_filesystem_manual(manual):
                fs_failure = self._coerce_filesystem_execution_failure(
                    error=error,
                    manual=manual,
                    tool_name=tool_name,
                    tool_args=args,
                    context=execution_context,
                    started_at=execution_started_at,
                )
                return self._attach_execution_timing(
                    fs_failure,
                    duration_ms=self._compute_duration_ms(execution_started_at),
                )

            if isinstance(error, ToolExecutionError):
                result_payload = error.context.get("result") if isinstance(error.context, dict) else None
                should_passthrough = getattr(self, "_should_passthrough_structured_failure", None)
                if isinstance(result_payload, dict) and callable(should_passthrough) and should_passthrough(manual):
                    return self._attach_execution_timing(
                        result_payload,
                        duration_ms=self._compute_duration_ms(execution_started_at),
                    )
                raise

            logger.error("Tool execution failed: %s", error, exc_info=True)
            raise ToolExecutionError(
                f"Tool execution failed for '{tool_name}': {error}",
                tool_name=tool_name,
                tool_args=args,
            ) from error

        finally:
            clear_active_approval = getattr(self, "_clear_active_exact_action_approval", None)
            if callable(clear_active_approval):
                clear_active_approval(execution_context)

    @staticmethod
    def _distributed_lock_requires_db(manual: dict[str, Any]) -> bool:
        metadata = manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {}
        for key in (
            "distributed_lock_required",
            "require_distributed_lock",
            "fail_closed_without_distributed_lock",
        ):
            if bool(metadata.get(key)):
                return True
        return str(metadata.get("distributed_lock_policy") or "").strip().lower() in {
            "required",
            "strict",
            "fail_closed",
            "fail-closed",
        }

    @staticmethod
    def _is_internal_argument_metadata_key(key: Any) -> bool:
        text = str(key or "")
        return text.startswith("_")

    @classmethod
    def _normalize_action_union_request_envelope_args(cls, manual: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
        inputs = manual.get("inputs") or manual.get("parameters")
        if not isinstance(inputs, dict):
            return args
        try:
            from kait_os_main.core.llm_direct.utils.contracts import infer_action_union_request_envelope_name
        except Exception as exc:
            logger.debug("[ToolExecutor] Failed to inspect action-union request envelope: %s", exc)
            return args

        envelope_name = infer_action_union_request_envelope_name(inputs)
        if not envelope_name or envelope_name not in args:
            return args
        envelope_value = args.get(envelope_name)
        if not isinstance(envelope_value, dict):
            return args
        sibling_keys = set(args.keys()) - {envelope_name}
        if sibling_keys and not all(cls._is_internal_argument_metadata_key(key) for key in sibling_keys):
            return args
        return dict(envelope_value)

    @staticmethod
    def _browser_session_alias_key(value: Any) -> str:
        text = str(value or "").strip()
        if text.startswith("surface:browser:"):
            return text.removeprefix("surface:browser:")
        if text.startswith("browser:"):
            return text.removeprefix("browser:")
        return text

    @classmethod
    def _normalize_runtime_tool_args(cls, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        normalized_tool_name = str(tool_name or "").strip().lower()
        if normalized_tool_name == "browser":
            merged = dict(args or {})
            adaptive_kwargs = merged.pop("_adaptive_kwargs", None)
            if isinstance(adaptive_kwargs, dict):
                for key, value in adaptive_kwargs.items():
                    merged.setdefault(str(key), value)
            request_payload = merged.pop("request", None)
            if isinstance(request_payload, dict):
                for key, value in request_payload.items():
                    merged.setdefault(str(key), value)
            session_id = merged.get("session_id")
            for alias in ("browser_session_id", "surface_session_id", "viewport_id"):
                alias_value = merged.pop(alias, None)
                if alias_value in (None, ""):
                    continue
                if (
                    session_id not in (None, "")
                    and cls._browser_session_alias_key(session_id) != cls._browser_session_alias_key(alias_value)
                ):
                    raise ValueError(f"Conflicting browser session aliases: session_id and {alias}")
                session_id = alias_value
            if session_id not in (None, ""):
                merged["session_id"] = session_id
            return merged
        if normalized_tool_name != "shell":
            return args
        try:
            from kait_os_main.tools.handlers.terminal.shell_args import normalize_shell_action_command_args

            return normalize_shell_action_command_args(tool_name, args)
        except Exception as exc:
            logger.debug("[ToolExecutor] Failed to normalize shell args: %s", exc)
            return args

    def _resolve_execution_context_for_lock(self, context: dict[str, Any] | None) -> dict[str, Any] | None:
        resolved: dict[str, Any] = {}

        executor_context = getattr(self, "context", None)
        if isinstance(executor_context, dict):
            explicit_clearable_keys = {"db", "unit_of_work", "uow"}
            for key, value in executor_context.items():
                if key in _UNTRUSTED_AUTHORIZATION_CONTEXT_KEYS:
                    continue
                if value is not None or key in explicit_clearable_keys:
                    resolved[key] = value

        for key, value in (
            ("db", getattr(self, "db", None)),
            ("unit_of_work", getattr(self, "unit_of_work", None)),
            ("session_id", getattr(self, "session_id", None)),
            ("ai_instance_id", getattr(self, "ai_instance_id", None)),
        ):
            if key not in resolved and value is not None:
                resolved[key] = value

        try:
            from kait_os_main.tools.tool_context import get_tool_execution_context

            tool_context = get_tool_execution_context()
            if isinstance(tool_context, dict):
                scope_already_active = bool(resolved.get("db_operation_scope_active"))
                for key, value in tool_context.items():
                    if key in _UNTRUSTED_AUTHORIZATION_CONTEXT_KEYS:
                        continue
                    if scope_already_active and key in {"db", "unit_of_work", "uow"}:
                        continue
                    if value is not None:
                        resolved[key] = value
        except Exception as exc:
            logger.debug("[ToolExecutor] Request tool context fallback unavailable: %s", exc)

        if isinstance(context, dict):
            explicit_clearable_keys = {"db", "unit_of_work", "uow"}
            for key, value in context.items():
                if key in _UNTRUSTED_AUTHORIZATION_CONTEXT_KEYS:
                    continue
                if value is not None or key in explicit_clearable_keys:
                    resolved[key] = value

        authenticated_owner_user_id = self._authenticated_owner_user_id()
        if authenticated_owner_user_id is not None:
            resolved["user_id"] = authenticated_owner_user_id
        elif not resolved.get("user_id"):
            user = resolved.get("user", getattr(self, "user", None))
            candidate_user_id = extract_user_id_candidate(user)
            if candidate_user_id is not None:
                resolved["user_id"] = str(candidate_user_id)

        return resolved

    def _resolve_execution_db_for_lock(self, context: dict[str, Any] | None) -> Any:
        if isinstance(context, dict):
            context_db = context.get("db")
            if context_db is not None:
                return context_db

        executor_db = getattr(self, "db", None)
        if executor_db is not None:
            return executor_db

        try:
            from kait_os_main.tools.tool_context import get_tool_execution_context

            tool_context = get_tool_execution_context() or {}
            context_db = tool_context.get("db")
            if context_db is not None:
                return context_db
        except Exception as context_error:
            logger.debug("[ToolExecutor] Failed to resolve db from tool context for lock: %s", context_error)

        return None

    def _resolve_execution_uow_for_lock(self, context: dict[str, Any] | None) -> Any:
        if isinstance(context, dict):
            for key in ("unit_of_work", "uow"):
                unit_of_work = context.get(key)
                if unit_of_work is not None:
                    return unit_of_work

        unit_of_work = getattr(self, "unit_of_work", None)
        if unit_of_work is not None:
            return unit_of_work

        try:
            from kait_os_main.tools.tool_context import get_tool_execution_context

            tool_context = get_tool_execution_context() or {}
            for key in ("unit_of_work", "uow"):
                unit_of_work = tool_context.get(key)
                if unit_of_work is not None:
                    return unit_of_work
        except Exception as context_error:
            logger.debug("[ToolExecutor] Failed to resolve unit of work for lock: %s", context_error)

        return None

    @asynccontextmanager
    async def _acquire_execution_lock_guard(
        self,
        *,
        manual: dict[str, Any],
        lock_spec: Any,
        execution_context: dict[str, Any] | None,
        tool_name: str,
        resolved_args: dict[str, Any],
    ):
        if lock_spec is None:
            yield
            return

        from kait_os_main.services.tools.execution_lock import acquire_tool_execution_guard

        db_for_lock = self._resolve_execution_db_for_lock(execution_context)
        distributed_requested = bool(getattr(lock_spec, "distributed", True))
        if (
            distributed_requested
            and db_for_lock is None
            and self._distributed_lock_requires_db(manual)
        ):
            unit_of_work = self._resolve_execution_uow_for_lock(execution_context)
            open_lock_scope = getattr(unit_of_work, "open", None)
            if callable(open_lock_scope):
                async with open_lock_scope("tool.execution_lock") as lock_db:
                    if lock_db is not None:
                        async with acquire_tool_execution_guard(
                            key=lock_spec.key,
                            timeout_ms=lock_spec.timeout_ms,
                            db_session=lock_db,
                            distributed=True,
                        ):
                            logger.debug(
                                "[ToolExecutor] Serial execution lock enabled for tool '%s': "
                                "reason=%s key=%s distributed=True owner=uow",
                                tool_name,
                                lock_spec.reason,
                                lock_spec.key,
                            )
                            yield
                        return

            from kait_os_main.core.exceptions import ToolExecutionError

            raise ToolExecutionError(
                f"Distributed execution lock is required for tool '{tool_name}' but no DB session/engine is available.",
                tool_name=tool_name,
                tool_args=resolved_args,
                lock_key=lock_spec.key,
                lock_reason=lock_spec.reason,
                distributed_lock_required=True,
                recoverable=False,
            )

        distributed_enabled = distributed_requested and db_for_lock is not None
        if distributed_requested and db_for_lock is None:
            logger.warning(
                "[ToolExecutor] Distributed execution lock requested for tool '%s' but no DB session/engine "
                "is available; using process-local serial guard only. key=%s reason=%s",
                tool_name,
                lock_spec.key,
                lock_spec.reason,
            )

        async with acquire_tool_execution_guard(
            key=lock_spec.key,
            timeout_ms=lock_spec.timeout_ms,
            db_session=db_for_lock,
            distributed=distributed_enabled,
        ):
            logger.debug(
                "[ToolExecutor] Serial execution lock enabled for tool '%s': reason=%s key=%s distributed=%s",
                tool_name,
                lock_spec.reason,
                lock_spec.key,
                distributed_enabled,
            )
            yield

    @staticmethod
    def _resolve_execution_lock_spec(
        *,
        manual: dict[str, Any],
        args: dict[str, Any],
        context: dict[str, Any] | None,
        tool_name: str,
    ):
        from kait_os_main.services.tools.execution_lock import (
            build_fallback_execution_lock_spec,
            resolve_tool_execution_lock_spec,
        )

        if not isinstance(manual, dict):
            logger.warning("[ToolExecutor] Invalid manual payload type for lock resolution: %s", type(manual))
            return None

        try:
            return resolve_tool_execution_lock_spec(
                manual=manual,
                args=args,
                context=context,
                tool_name=tool_name,
            )
        except Exception as lock_error:
            logger.warning("[ToolExecutor] Failed to resolve execution lock spec for '%s': %s", tool_name, lock_error)
            metadata = manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {}
            try:
                from kait_os_main.core.exceptions import ToolExecutionError
                from kait_os_main.tools.execution_lock_policy import is_mutating_tool_invocation

                fail_closed_requested = str(
                    metadata.get("lock_resolution_failure_policy")
                    or metadata.get("lock_failure_policy")
                    or ""
                ).strip().lower() in {"fail_closed", "fail-closed", "error", "strict"}
                mutating_invocation = is_mutating_tool_invocation(
                    manual=manual,
                    args=args,
                    tool_name=tool_name,
                )
                if mutating_invocation or fail_closed_requested:
                    raise ToolExecutionError(
                        f"Tool execution lock resolution failed for mutating/strict tool '{tool_name}': {lock_error}",
                        tool_name=tool_name,
                        tool_args=args,
                        lock_resolution_failed=True,
                        lock_error=str(lock_error),
                        recoverable=False,
                    ) from lock_error
            except ToolExecutionError:
                raise
            except Exception as policy_error:
                logger.warning(
                    "[ToolExecutor] Failed to evaluate lock fail-closed policy for '%s': %s",
                    tool_name,
                    policy_error,
                )

            fallback = build_fallback_execution_lock_spec(
                manual=manual,
                args=args,
                context=context,
                tool_name=tool_name,
            )
            if fallback is not None:
                logger.warning(
                    "[ToolExecutor] Fallback execution lock enabled for non-mutating/compat tool '%s': key=%s",
                    tool_name,
                    fallback.key,
                )
            return fallback

    def _normalize_inputs(self, args: Any) -> dict[str, Any]:
        """입력값 정규화 및 타입 검사."""
        if type(args).__name__ in ["MapComposite", "RepeatedComposite"]:
            args = convert_protobuf_to_dict(args)
            logger.debug("Converted protobuf object to native Python type for tool execution")
        elif not isinstance(args, dict):
            raise ValueError(f"Invalid arguments type: {type(args)}. Arguments must be a dictionary")
        return convert_protobuf_to_dict(args)

    async def _reenforce_resolved_shell_policy(
        self,
        *,
        manual: dict[str, Any],
        raw_args: dict[str, Any],
        resolved_args: dict[str, Any],
        context: dict[str, Any] | None,
    ) -> None:
        """Re-evaluate changed shell inputs after attachment/env expansion.

        Pre-approval tokens describe the raw request. They must not authorize a
        different command produced later by template resolution. Explicit
        ``skip_hitl`` remains valid for an already-approved retry, but semantic
        deny checks are still enforced through the shared shell policy owner.
        """
        tool_name = str(manual.get("name") or "unknown_tool")
        if not self._is_shell_runtime_tool(tool_name) or not self._shell_policy_inputs_changed(
            tool_name,
            raw_args,
            resolved_args,
        ):
            return

        resolved_context = dict(context or {})
        resolved_context.pop("approved_actions", None)
        resolved_context.pop("approved_tool_names", None)
        run_cache = resolved_context.get("run_cache")
        if isinstance(run_cache, dict):
            resolved_context["run_cache"] = {
                key: value
                for key, value in run_cache.items()
                if key not in {"_approved_actions", "_approved_tool_names"}
            }

        if resolved_context.get("skip_hitl"):
            from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService
            from kait_os_main.tools.handlers.terminal.shell_semantic_preflight import (
                build_shell_policy_input_fingerprint,
            )

            tool_call_id = str(resolved_context.get("tool_call_id") or "").strip()
            resolved_fingerprint = build_shell_policy_input_fingerprint(tool_name, resolved_args)
            claim_shell_fingerprint = getattr(self, "_claim_shell_policy_fingerprint", None)
            fingerprint_claimed = bool(
                callable(claim_shell_fingerprint)
                and claim_shell_fingerprint(
                    tool_call_id=tool_call_id,
                    expected_fingerprint=resolved_fingerprint,
                    context=context,
                )
            )
            if not fingerprint_claimed:
                permission_level = service_ports.get_permission_level_enum()
                tool_permission_error_type = service_ports.get_tool_permission_error_type()
                raise tool_permission_error_type(
                    tool_name=tool_name,
                    reason="Resolved shell input no longer matches the approved execution fingerprint",
                    permission_level=permission_level.DENY,
                )

            resolved_context.pop("skip_hitl", None)
            if isinstance(resolved_context.get("authorization_snapshot"), dict):
                # The resolved-shell fingerprint is the action-time approval
                # evidence. Convert it into one local exact-action claim only
                # after the fingerprint has been atomically consumed.
                resolved_context["approved_actions"] = [
                    ApprovalPolicyService().fingerprint_action(tool_name, resolved_args)
                ]
                await self._enforce_policy(manual, resolved_args, resolved_context)
                if isinstance(context, dict) and ApprovalPolicyService().is_active_exact_action_approved(
                    tool_name, resolved_args, resolved_context,
                ):
                    context["_active_exact_action_approval"] = resolved_context["_active_exact_action_approval"]
                return

            connector_policy = await self._resolve_connector_policy(
                manual=manual,
                tool_name=tool_name,
                tool_args=resolved_args,
                context=self._build_approval_context(resolved_context),
            )
            if connector_policy.get("deny") is True:
                permission_level = service_ports.get_permission_level_enum()
                tool_permission_error_type = service_ports.get_tool_permission_error_type()
                raise tool_permission_error_type(
                    tool_name=tool_name,
                    reason=str(
                        connector_policy.get("deny_detail")
                        or connector_policy.get("deny_reason")
                        or "Resolved shell execution denied by policy"
                    ),
                    permission_level=permission_level.DENY,
                )
            return

        await self._enforce_policy(manual, resolved_args, resolved_context)

    async def _enforce_raw_denial_policy(
        self,
        *,
        tool_name: str,
        tool_args: dict[str, Any],
        manual: dict[str, Any],
        context: dict[str, Any] | None,
    ) -> None:
        """Run the optional raw fail-fast denial owner before argument preparation."""

        raw_denial_policy = getattr(self, "_apply_raw_denial_policy", None)
        if not callable(raw_denial_policy):
            return
        await raw_denial_policy(
            tool_name=tool_name,
            tool_args=tool_args,
            manual=manual,
            context=context,
        )

    async def _enforce_policy(
        self,
        manual: dict[str, Any],
        args: dict[str, Any],
        context: dict[str, Any] | None,
    ) -> None:
        """정책 및 승인 검사."""
        tool_name = manual.get("name", "unknown_tool")
        from .direct_tool_approval import get_direct_approval_context

        direct_context = get_direct_approval_context(context)
        if direct_context is not None:
            from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService, ApprovalStatus

            approval_context = self._build_approval_context(context)
            connector = await self._resolve_connector_policy(
                manual=manual, tool_name=tool_name, tool_args=args, context=approval_context,
            )
            approval_context["connector_policy"] = connector
            denial = ApprovalPolicyService().evaluate_denial(
                tool_name=tool_name, tool_args=args, manual=manual, context=approval_context,
            )
            if denial.status == ApprovalStatus.DENY:
                raise service_ports.get_tool_permission_error_type()(
                    tool_name=tool_name, reason=denial.reason,
                    permission_level=service_ports.get_permission_level_enum().DENY,
                )
            snapshot = dict(context.get("authorization_snapshot") or {})
            snapshot["direct_connector_policy"] = connector
            fingerprint = direct_context.observe(tool_name, args, manual, snapshot)
            if fingerprint is not None:
                context["approved_actions"] = [fingerprint]
        await self._apply_approval_policy(
            tool_name=tool_name,
            tool_args=args,
            manual=manual,
            context=context,
        )
