from __future__ import annotations

from typing import Any

from kait_os_main.schemas.context import ContextPart


class KaitContextopsFilter:
    def __init__(self, db_connection):
        self.db = db_connection

    async def apply(self, processor, pipeline_state: dict[str, Any], user_id: str | None = None):
        _ = processor
        _ = user_id

        contract_revision = str(pipeline_state.get("contract_revision", "plugin-first:v1"))
        return [
            ContextPart(
                type="system_prompt",
                content=(
                    "Plugin-first mode is enabled. Prefer registered plugin handlers and "
                    "validated manifests. Do not create untracked fallback paths."
                ),
                metadata={
                    "source": "kait.contextops",
                    "contract_revision": contract_revision,
                },
            )
        ]
