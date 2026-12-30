from __future__ import annotations

from typing import Any

from ._helpers import require_provider
from .contracts import UserEnvServicePort
from .keys import (
    CONNECTOR_REGISTRY,
    DOCUMENT_INTELLIGENCE_SERVICE,
    ORCHESTRATOR_MANAGER,
    PROVIDER_OAUTH_SERVICE,
    PROVIDER_OAUTH_RUNTIME_API,
    UNIVERSAL_CONTENT_HANDLER_CLASS,
    URL_CONTENT_PARSER,
    USER_ENV_SERVICE,
)


def get_user_env_service() -> UserEnvServicePort:
    provider = require_provider(USER_ENV_SERVICE)
    return provider()


def get_provider_oauth_service() -> Any:
    provider = require_provider(PROVIDER_OAUTH_SERVICE)
    return provider()


def get_provider_oauth_runtime_api() -> Any:
    provider = require_provider(PROVIDER_OAUTH_RUNTIME_API)
    return provider()


def get_document_intelligence_service() -> Any:
    provider = require_provider(DOCUMENT_INTELLIGENCE_SERVICE)
    return provider()


def get_orchestrator_manager() -> Any:
    provider = require_provider(ORCHESTRATOR_MANAGER)
    return provider()


def get_connector_registry() -> Any:
    provider = require_provider(CONNECTOR_REGISTRY)
    return provider()


def get_universal_content_handler_class() -> type[Any] | None:
    provider = require_provider(UNIVERSAL_CONTENT_HANDLER_CLASS)
    return provider()


def parse_url_with_service(url: str) -> tuple[str, str]:
    provider = require_provider(URL_CONTENT_PARSER)
    parser_class = provider()
    parse_url = getattr(parser_class, "parse_url", None)
    if not callable(parse_url):
        raise TypeError("url_content_parser runtime port must expose parse_url(url)")
    return parse_url(url)
