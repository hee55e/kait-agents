"""Input injection attachment conversion helpers."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

from kait_os_main.schemas.conversation import Attachment


async def _get_storage_bytes(*, domain: str, key: str) -> bytes | None:
    from kait_os_main.services.system.storage_factory import get_storage_router

    storage = get_storage_router().get_storage(domain)
    if await storage.exists(key):
        return await storage.read_bytes(key)
    return None


def _get_local_bytes(path: Path) -> bytes | None:
    if path.exists():
        return path.read_bytes()
    return None


async def convert_injected_attachments(
    *,
    injected_attachments: list[dict[str, Any]],
    log: Any,
) -> list[Attachment]:
    """input_injection 첨부파일(storage/path)를 Attachment(content_base64)로 변환."""

    converted_attachments: list[Attachment] = []
    for att in injected_attachments:
        try:
            content_base64 = None
            filename = att.get("filename")
            mime = att.get("mime") or att.get("mime_type") or "application/octet-stream"

            inline_content_base64 = att.get("content_base64")
            if isinstance(inline_content_base64, str) and inline_content_base64.strip():
                content_base64 = inline_content_base64.strip()
                if not filename:
                    filename = "attachment.bin"

            if att.get("storage_key"):
                domain = att.get("storage_domain", "files")
                key = att["storage_key"]
                if not filename:
                    filename = Path(key).name

                try:
                    storage_bytes = await _get_storage_bytes(domain=domain, key=key)
                    if storage_bytes:
                        content_base64 = base64.b64encode(storage_bytes).decode("utf-8")
                        log.info(
                            "[ConversationService] 📎 Loaded attachment from storage: %s (domain=%s)",
                            key,
                            domain,
                        )
                except Exception as ex:
                    log.warning(f"[ConversationService] Failed to load from storage: {ex}")

            if not content_base64 and att.get("path"):
                att_path = Path(att.get("path"))
                if not filename:
                    filename = att_path.name

                local_bytes = _get_local_bytes(att_path)
                if local_bytes:
                    content_base64 = base64.b64encode(local_bytes).decode("utf-8")
                    log.info(f"[ConversationService] 📎 Loaded attachment from local path: {att_path}")

            if content_base64:
                converted_attachments.append(
                    Attachment(
                        filename=filename or "attachment.bin",
                        content_base64=content_base64,
                        mime=mime,
                    )
                )
        except Exception as ex:
            log.warning(f"[ConversationService] Failed to convert attachment: {ex}")

    return converted_attachments
