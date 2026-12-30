"""
Graph Generation Resource

API wrapper for AI-based graph generation.
"""

from kait_os_main.kait_sdk.models import (
    GenerateGraphRequest,
    GenerateGraphResponse,
    RelayoutRequest,
    RelayoutResponse,
    ValidateGraphRequest,
    ValidateGraphResponse,
)
from kait_os_main.kait_sdk.resources.base import BaseResource


class GraphGenerationResource(BaseResource):
    """Graph Generation API operations."""

    async def generate(self, request: GenerateGraphRequest) -> GenerateGraphResponse:
        response = await self._request(
            "POST",
            "/api/v1/graph-generation/generate",
            json=request.model_dump(mode="json", exclude_none=True),
        )
        return GenerateGraphResponse(**response)

    async def validate(self, request: ValidateGraphRequest) -> ValidateGraphResponse:
        response = await self._request(
            "POST",
            "/api/v1/graph-generation/validate",
            json=request.model_dump(mode="json", exclude_none=True),
        )
        return ValidateGraphResponse(**response)

    async def validate_sync(self, request: ValidateGraphRequest) -> ValidateGraphResponse:
        response = await self._request(
            "POST",
            "/api/v1/graph-generation/validate-sync",
            json=request.model_dump(mode="json", exclude_none=True),
        )
        return ValidateGraphResponse(**response)

    async def relayout(self, request: RelayoutRequest) -> RelayoutResponse:
        response = await self._request(
            "POST",
            "/api/v1/graph-generation/relayout",
            json=request.model_dump(mode="json", exclude_none=True),
        )
        return RelayoutResponse(**response)
