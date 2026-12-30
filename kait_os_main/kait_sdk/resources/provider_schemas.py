"""
Provider Schemas Resource

Query provider configuration schemas for dynamic UI generation.
Each LLM provider (Google, OpenAI, Anthropic, etc.) has different configuration options,
and this resource helps discover those options programmatically.
"""

from typing import Any

from kait_os_main.kait_sdk.resources.base import BaseResource


class ProviderSchemasResource(BaseResource):
    """
    Provider Schemas Resource

    Provides methods for discovering available LLM providers and their configuration schemas.
    Useful for building dynamic configuration UIs that adapt to each provider's specific settings.
    """

    async def list_providers(self) -> dict[str, Any]:
        """
        List all available LLM providers with basic information.

        Returns:
            Dict containing:
                - providers: List of provider objects
                  - provider: Provider internal name (e.g., "google", "openai", "anthropic")
                  - display_name: Human-readable name (e.g., "Google (Gemini)")
                  - icon: Icon identifier
                  - color: Brand color hex code
                  - version: Schema version
                  - description: Provider description

        Example:
            >>> result = await client.provider_schemas.list_providers()
            >>> for provider in result['providers']:
            >>>     print(f"{provider['display_name']} ({provider['provider']})")
            >>>     print(f"  Color: {provider['color']}, Icon: {provider['icon']}")
        """
        response = await self._request("GET", "/api/v1/providers/")
        return response

    async def get_schema(self, provider: str) -> dict[str, Any]:
        """
        Get configuration schema for a specific provider.

        Args:
            provider: Provider name (e.g., "google", "openai", "anthropic")

        Returns:
            Dict containing provider configuration schema:
                - provider: Provider internal name
                - display_name: Human-readable name
                - supported_models: List of available models
                - config_options: List of configuration options
                  - key: Configuration key name
                  - type: Input type (select, text, number, boolean, etc.)
                  - label: Human-readable label
                  - options: Available options (for select type)
                  - default: Default value
                  - required: Whether this field is required
                  - description: Help text

        Example:
            >>> schema = await client.provider_schemas.get_schema("google")
            >>> print(f"Provider: {schema['display_name']}")
            >>> print(f"Models: {', '.join(schema['supported_models'])}")
            >>> for option in schema['config_options']:
            >>>     print(f"  {option['label']} ({option['key']}): {option['type']}")

        Note:
            The schema defines what configuration UI should be shown for each provider.
            For example, Google might have "media_resolution" (select), while OpenAI
            might have "temperature" (number). This enables dynamic UI generation.
        """
        response = await self._request("GET", f"/api/v1/providers/{provider}/schema")
        return response

    async def list_stt_providers(self) -> dict[str, Any]:
        """
        List available STT providers.

        Returns:
            Dict containing STT provider list
        """
        return await self._request("GET", "/api/v1/providers/stt/")

    async def get_stt_schema(self, provider: str) -> dict[str, Any]:
        """
        Get configuration schema for a specific STT provider.

        Args:
            provider: STT provider name

        Returns:
            Provider schema payload
        """
        return await self._request("GET", f"/api/v1/providers/stt/{provider}/schema")

    async def list_tts_providers(self) -> dict[str, Any]:
        """
        List available TTS providers.

        Returns:
            Dict containing TTS provider list
        """
        return await self._request("GET", "/api/v1/providers/tts/")

    async def get_tts_schema(self, provider: str) -> dict[str, Any]:
        """
        Get configuration schema for a specific TTS provider.

        Args:
            provider: TTS provider name

        Returns:
            Provider schema payload
        """
        return await self._request("GET", f"/api/v1/providers/tts/{provider}/schema")

    async def list_music_generation_providers(self) -> dict[str, Any]:
        """
        List available music generation providers.

        Returns:
            Dict containing music generation provider list
        """
        return await self._request("GET", "/api/v1/providers/music/")

    async def get_music_generation_schema(self, provider: str) -> dict[str, Any]:
        """
        Get configuration schema for a specific music generation provider.

        Args:
            provider: Music generation provider name

        Returns:
            Provider schema payload
        """
        return await self._request("GET", f"/api/v1/providers/music/{provider}/schema")
