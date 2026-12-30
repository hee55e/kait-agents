"""
Base Resource Module

Provides common functionality for all API resource modules.
"""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import httpx

    from kait_os_main.kait_sdk.auth import AuthManager


class BaseResource:
    """
    Base class for all API resource modules.

    Provides common HTTP request methods and auth management.
    """

    def __init__(
        self,
        http_client: "httpx.AsyncClient",
        auth_manager: "AuthManager",
        base_url: str,
        max_retries: int = 3,
    ):
        """
        Initialize base resource.

        Args:
            http_client: Shared async HTTP client
            auth_manager: Auth manager for JWT tokens
            base_url: API base URL
            max_retries: Max retry attempts for requests
        """
        self._http_client = http_client
        self._auth = auth_manager
        self._base_url = base_url.rstrip("/")
        self._max_retries = max_retries

    async def _request(
        self,
        method: str,
        endpoint: str,
        auth_required: bool = True,
        **kwargs,
    ) -> dict[str, Any]:
        """
        Internal HTTP request method.

        Args:
            method: HTTP method (GET, POST, PUT, DELETE, PATCH)
            endpoint: API endpoint path
            auth_required: Whether authentication is required
            **kwargs: Additional httpx request parameters

        Returns:
            Response JSON as dict

        Raises:
            KAITAPIException: API error
            NetworkError: Network error
            KAITTimeoutError: Timeout error
        """
        import logging

        import httpx

        from kait_os_main.kait_sdk.exceptions import (
            KAITAPIException,
            KAITTimeoutError,
            NetworkError,
        )

        logger = logging.getLogger(__name__)
        url = f"{self._base_url}{endpoint}"

        # Add auth headers
        headers = kwargs.pop("headers", {})
        if auth_required:
            auth_headers = await self._auth.get_headers()
            headers.update(auth_headers)

        # Retry logic
        for attempt in range(self._max_retries):
            try:
                response = await self._http_client.request(
                    method=method,
                    url=url,
                    headers=headers,
                    **kwargs,
                )

                # Error handling
                if response.status_code >= 400:
                    raise KAITAPIException.from_response(response)

                # Handle 204 No Content
                if response.status_code == 204 or not response.content:
                    return {"success": True}

                # Return JSON
                if response.headers.get("content-type", "").startswith("application/json"):
                    return response.json()
                else:
                    return {"text": response.text}

            except httpx.TimeoutException as e:
                if attempt == self._max_retries - 1:
                    raise KAITTimeoutError(f"Request timeout after {self._max_retries} attempts") from e
                logger.warning(f"Timeout on attempt {attempt + 1}/{self._max_retries}, retrying...")

            except httpx.NetworkError as e:
                if attempt == self._max_retries - 1:
                    raise NetworkError(f"Network error after {self._max_retries} attempts: {e}") from e
                logger.warning(f"Network error on attempt {attempt + 1}/{self._max_retries}, retrying...")

            except KAITAPIException:
                # Don't retry API errors
                raise

        # Should never reach here
        raise RuntimeError("Unexpected state in _request retry loop")
