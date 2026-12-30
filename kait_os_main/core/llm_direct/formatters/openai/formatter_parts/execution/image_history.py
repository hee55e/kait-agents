"""Generated-image history carryover policy and image_generation replay detection."""
# quality-gate: allow-any because=provider wire payloads are untyped JSON at this boundary; code moved verbatim from formatter.py (openai_formatter split), annotation-level Any count unchanged

from typing import Any

from kait_os_main.core.common.enums import ContentPartType


class OpenAIGeneratedImageHistoryMixin:
    """Decide how assistant-generated images re-enter Responses input.

    Default policy is ``never``: generated media stays in assistant history
    and only an explicit compatibility override re-projects it as user input.
    """

    @staticmethod
    def _coerce_generated_image_history_carryover(value: Any) -> str | None:
        """Normalize the legacy generated-image ``input_image`` bridge policy.

        Assistant-generated media belongs to assistant history.  Re-projecting it
        into a later user message changes authorship and falsely claims that the
        user attached the asset on that turn.  The legacy bridge therefore remains
        available only as an explicit opt-in compatibility policy.
        """
        if isinstance(value, bool):
            return "always" if value else "never"
        if isinstance(value, str):
            normalized = value.strip().lower().replace("-", "_").replace(" ", "_")
            if normalized in {
                "1",
                "true",
                "yes",
                "on",
                "enabled",
                "enable",
                "always",
                "legacy_always",
            }:
                return "always"
            if normalized in {
                "auto",
                "default",
                "history",
                "history_context",
                "standard",
                "standard_history",
                "legacy_auto",
            }:
                return "auto"
            if normalized in {
                "0",
                "false",
                "no",
                "off",
                "disabled",
                "disable",
                "never",
                "none",
                "explicit",
                "explicit_only",
                "explicit_reference_only",
            }:
                return "never"
        return None

    def _resolve_generated_image_history_carryover_policy(self) -> str:
        """Resolve previous generated-image legacy carryover policy.

        Default is ``never``. Generated images stay in their original assistant
        message and become model input again only through an explicit user source,
        attachment, or an explicit ``always`` compatibility override.  ``auto`` is
        accepted for mixed-version configuration but follows the safe non-attach
        behavior rather than guessing user intent.
        """
        cfg = self._provider_config if isinstance(self._provider_config, dict) else {}
        raw_nested = cfg.get("config")
        nested = raw_nested if isinstance(raw_nested, dict) else {}

        containers: list[dict[str, Any]] = []
        for candidate in (cfg, nested):
            if isinstance(candidate, dict):
                containers.append(candidate)
                for child_key in ("image_generation", "image_generation_config"):
                    child = candidate.get(child_key)
                    if isinstance(child, dict):
                        containers.append(child)

        keys = (
            "generated_image_history_carryover",
            "image_generation_history_carryover",
            "history_carryover",
            "auto_image_edit_continuity",
            "enable_generated_image_history_carryover",
            "enable_image_generation_history_carryover",
        )
        for container in containers:
            for key in keys:
                if key not in container:
                    continue
                coerced = self._coerce_generated_image_history_carryover(
                    container.get(key)
                )
                if coerced is not None:
                    return coerced

        return "never"

    @staticmethod
    def _should_attach_pending_generated_image_history(*, policy: str) -> bool:
        return policy == "always"

    @staticmethod
    def _is_kait_generated_image_reference(value: Any) -> bool:
        if not isinstance(value, str):
            return False
        normalized = value.strip()
        return (
            normalized.startswith("/api/v1/image-search/assets/")
            or "/api/v1/image-search/assets/" in normalized
        )

    @staticmethod
    def _is_resolved_image_data_url(value: Any) -> bool:
        if not isinstance(value, str):
            return False
        normalized = value.strip().lower()
        return normalized.startswith("data:image/") and ";base64," in normalized

    @classmethod
    def _is_generated_image_history_reference(cls, value: Any) -> bool:
        return cls._is_kait_generated_image_reference(
            value
        ) or cls._is_resolved_image_data_url(value)

    @staticmethod
    def _extract_image_history_reference(part: dict[str, Any]) -> Any:
        image_payload = (
            part.get("image_url") if isinstance(part.get("image_url"), dict) else {}
        )
        if isinstance(image_payload, dict) and image_payload.get("url") is not None:
            return image_payload.get("url")

        source = part.get("source") if isinstance(part.get("source"), dict) else {}
        if isinstance(source, dict) and source.get("url") is not None:
            return source.get("url")

        return part.get("image_url") or part.get("url")

    @classmethod
    def _is_assistant_generated_image_only_content(cls, content_parts: Any) -> bool:
        if not isinstance(content_parts, list) or not content_parts:
            return False
        saw_generated_image = False
        for part in content_parts:
            if not isinstance(part, dict):
                return False
            part_type = str(part.get("type") or "").strip().lower()
            if part_type in {ContentPartType.IMAGE_URL.value, "image_url"}:
                image_url = cls._extract_image_history_reference(part)
                if not cls._is_generated_image_history_reference(image_url):
                    return False
                saw_generated_image = True
                continue
            if part_type in {ContentPartType.IMAGE.value, "image", "input_image"}:
                image_url = cls._extract_image_history_reference(part)
                if cls._is_generated_image_history_reference(image_url):
                    saw_generated_image = True
                    continue
                return False
            return False
        return saw_generated_image

    @classmethod
    def _is_unresolved_generated_image_reference_content(
        cls, content_parts: Any
    ) -> bool:
        # MultimodalHandler rewrites resolvable local generated images to data: URLs before this formatter.
        # If a /api/v1/image-search/assets/... reference remains here, it is stale/corrupt history and
        # the paired image_generation_call id may have been created under store=false or otherwise lost.
        if not isinstance(content_parts, list) or not content_parts:
            return False
        saw_unresolved_reference = False
        for part in content_parts:
            if not isinstance(part, dict):
                return False
            part_type = str(part.get("type") or "").strip().lower()
            if part_type not in {
                ContentPartType.IMAGE_URL.value,
                "image_url",
                ContentPartType.IMAGE.value,
                "image",
                "input_image",
            }:
                return False
            image_url = cls._extract_image_history_reference(part)
            if not cls._is_kait_generated_image_reference(image_url):
                return False
            saw_unresolved_reference = True
        return saw_unresolved_reference

    @classmethod
    def _is_promotable_generated_image_history_part(cls, part: dict[str, Any]) -> bool:
        part_type = str(part.get("type") or "").strip().lower()
        if part_type in {ContentPartType.IMAGE_URL.value, "image_url"}:
            return cls._is_generated_image_history_reference(
                cls._extract_image_history_reference(part)
            )
        if part_type in {ContentPartType.IMAGE.value, "image", "input_image"}:
            reference = cls._extract_image_history_reference(part)
            if cls._is_generated_image_history_reference(reference):
                return True
            for key in ("image_base64", "data"):
                if cls._is_resolved_image_data_url(part.get(key)):
                    return True
            source = part.get("source") if isinstance(part.get("source"), dict) else {}
            if isinstance(source, dict):
                if cls._is_generated_image_history_reference(source.get("url")):
                    return True
                if cls._is_resolved_image_data_url(source.get("data")):
                    return True
        return False

    def _build_image_generation_history_input_images(
        self,
        content_parts: Any,
        *,
        normalize_to_jpeg: bool = False,
    ) -> list[dict[str, Any]]:
        if not isinstance(content_parts, list):
            return []

        image_entries: list[dict[str, Any]] = []
        for part in content_parts:
            if not isinstance(part, dict):
                continue
            part_type = str(part.get("type") or "").strip().lower()
            entry: dict[str, Any] | None = None

            if part_type in {ContentPartType.IMAGE_URL.value, "image_url"}:
                image_payload = part.get("image_url", {})
                if not isinstance(image_payload, dict):
                    image_payload = {"url": image_payload}
                entry = self._build_responses_input_image_entry(
                    image_url=image_payload.get("url"),
                    image_base64=image_payload.get("data"),
                    media_type=image_payload.get("media_type"),
                    mime_type=image_payload.get("mime_type"),
                    detail=image_payload.get("detail"),
                    file_id=image_payload.get("file_id"),
                    normalize_to_jpeg=normalize_to_jpeg,
                )
            elif part_type in {ContentPartType.IMAGE.value, "image"}:
                source = part.get("source", {})
                if not isinstance(source, dict):
                    source = {}
                entry = self._build_responses_input_image_entry(
                    image_url=source.get("url") or part.get("url"),
                    image_base64=(
                        source.get("data") if source.get("type") == "base64" else None
                    )
                    or part.get("image_base64")
                    or part.get("data"),
                    media_type=source.get("media_type") or part.get("media_type"),
                    mime_type=source.get("mime_type") or part.get("mime_type"),
                    detail=source.get("detail") or part.get("detail"),
                    file_id=source.get("file_id") or part.get("file_id"),
                    normalize_to_jpeg=normalize_to_jpeg,
                )
            elif part_type == "input_image":
                entry = self._build_responses_input_image_entry(
                    image_url=part.get("image_url"),
                    image_base64=part.get("image_base64"),
                    media_type=part.get("media_type"),
                    mime_type=part.get("mime_type"),
                    detail=part.get("detail"),
                    file_id=part.get("file_id"),
                    normalize_to_jpeg=normalize_to_jpeg,
                )

            if entry:
                image_entries.append(entry)

        return image_entries

    @staticmethod
    def _normalize_function_name_from_tool_call(tool_call: dict[str, Any]) -> str:
        function_payload = (
            tool_call.get("function")
            if isinstance(tool_call.get("function"), dict)
            else {}
        )
        raw_name = (
            function_payload.get("name")
            or tool_call.get("name")
            or tool_call.get("tool_name")
        )
        return str(raw_name or "").strip()

    @classmethod
    def _is_image_generation_tool_call(cls, tool_call: dict[str, Any]) -> bool:
        return (
            cls._normalize_function_name_from_tool_call(tool_call) == "image_generation"
        )

    @staticmethod
    def _is_image_generation_tool_result_message(
        message: dict[str, Any], native_image_generation_call_ids: set[str]
    ) -> bool:
        tool_call_id = str(
            message.get("tool_call_id") or message.get("call_id") or ""
        ).strip()
        tool_name = str(message.get("name") or message.get("tool_name") or "").strip()
        return bool(
            tool_name == "image_generation"
            or (tool_call_id and tool_call_id in native_image_generation_call_ids)
        )
