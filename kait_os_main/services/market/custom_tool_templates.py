from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any

from kait_os_main.schemas.market import MarketProductDetail

MARKET_CUSTOM_TOOL_GENERATION_VERSION = "market_custom_tool_v0"
MARKET_CUSTOM_TOOL_CATEGORY = "market/generated"


@dataclass(frozen=True)
class MarketCustomToolTemplate:
    adapter_key: str
    supported_integration_modes: tuple[str, ...]
    supported_provider_ids: tuple[str, ...]
    expected_env_var_names: tuple[str, ...]
    display_suffix: str
    description: str
    category: str
    tags: tuple[str, ...]
    provider_type: str
    url_template: str
    http_method: str
    headers: dict[str, Any]
    body_template: dict[str, Any]
    inputs: dict[str, Any]
    outputs: dict[str, Any]


def build_market_generated_tool_name(product: MarketProductDetail) -> str:
    slug = str(product.slug or "").strip().lower().replace("-", "_")
    slug = re.sub(r"[^a-z0-9_]+", "_", slug)
    slug = re.sub(r"_+", "_", slug).strip("_")
    if not slug:
        slug = "product"
    tool_name = f"market_{slug}"
    if len(tool_name) <= 100:
        return tool_name

    digest = hashlib.sha256(tool_name.encode("utf-8")).hexdigest()[:12]
    return f"{tool_name[:87]}_{digest}"


def build_market_generated_tool_display_name(
    product: MarketProductDetail,
    template: MarketCustomToolTemplate,
) -> str:
    return f"{product.display.name} {template.display_suffix}".strip()


def build_market_generated_tool_description(
    product: MarketProductDetail,
    template: MarketCustomToolTemplate,
) -> str:
    return (
        f"{template.description} Generated deterministically from the {product.display.name} "
        "market manifest for connected KAIT provisioning."
    )


def build_market_generated_tool_metadata(
    *,
    product: MarketProductDetail,
    template: MarketCustomToolTemplate,
) -> dict[str, Any]:
    return {
        "market_generated": True,
        "market_product_slug": product.slug,
        "market_product_id": product.product_id,
        "market_provider_id": product.provider.provider_id,
        "market_adapter_key": template.adapter_key,
        "market_generation_version": MARKET_CUSTOM_TOOL_GENERATION_VERSION,
    }


def build_market_generated_tool_definition(
    *,
    product: MarketProductDetail,
    template: MarketCustomToolTemplate,
) -> dict[str, Any]:
    tool_name = build_market_generated_tool_name(product)
    return {
        "name": tool_name,
        "display_name": build_market_generated_tool_display_name(product, template),
        "description": build_market_generated_tool_description(product, template),
        "version": "1.0.0",
        "category": template.category,
        "tags": list(template.tags),
        "env_keys": list(template.expected_env_var_names),
        "tool_provider": {
            "provider_type": template.provider_type,
            "url_template": template.url_template,
            "http_method": template.http_method,
            "headers": dict(template.headers),
            "body_template": dict(template.body_template),
        },
        "inputs": template.inputs,
        "outputs": template.outputs,
        "metadata": build_market_generated_tool_metadata(product=product, template=template),
    }


MARKET_CUSTOM_TOOL_TEMPLATES: dict[str, MarketCustomToolTemplate] = {
    "generic_http_search": MarketCustomToolTemplate(
        adapter_key="generic_http_search",
        supported_integration_modes=("http_api",),
        supported_provider_ids=("tavily",),
        expected_env_var_names=("TAVILY_API_KEY",),
        display_suffix="Search Tool",
        description=(
            "HTTP search tool that calls Tavily's official /search endpoint using bearer authentication."
        ),
        category=MARKET_CUSTOM_TOOL_CATEGORY,
        tags=("market-generated", "market-search", "http", "tavily"),
        provider_type="http",
        url_template="https://api.tavily.com/search",
        http_method="POST",
        headers={
            "Authorization": "Bearer ${env.TAVILY_API_KEY}",
            "Content-Type": "application/json",
        },
        body_template={
            "query": "${inputs.query}",
            "topic": "${inputs.topic}",
            "search_depth": "${inputs.search_depth}",
            "max_results": "${inputs.max_results}",
            "time_range": "${inputs.time_range}",
            "include_answer": "${inputs.include_answer}",
            "include_raw_content": "${inputs.include_raw_content}",
            "include_images": "${inputs.include_images}",
            "include_image_descriptions": "${inputs.include_image_descriptions}",
            "include_domains": "${inputs.include_domains}",
            "exclude_domains": "${inputs.exclude_domains}",
        },
        inputs={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query string."},
                "topic": {
                    "type": "string",
                    "enum": ["general", "news", "finance"],
                    "default": "general",
                    "description": "Tavily topic selector.",
                },
                "search_depth": {
                    "type": "string",
                    "enum": ["basic", "advanced"],
                    "default": "basic",
                    "description": "Search depth for Tavily search.",
                },
                "max_results": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                    "default": 5,
                    "description": "Maximum number of search results to return.",
                },
                "time_range": {
                    "type": "string",
                    "enum": ["day", "week", "month", "year"],
                    "description": "Optional recency filter.",
                },
                "include_answer": {
                    "type": ["boolean", "string"],
                    "default": True,
                    "description": "Include Tavily answer synthesis when supported.",
                },
                "include_raw_content": {
                    "type": ["boolean", "string"],
                    "default": False,
                    "description": "Include deeper page content when needed.",
                },
                "include_images": {
                    "type": "boolean",
                    "default": False,
                    "description": "Include image URLs in the response.",
                },
                "include_image_descriptions": {
                    "type": "boolean",
                    "default": False,
                    "description": "Include descriptions for returned images.",
                },
                "include_domains": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Restrict search to a domain allowlist.",
                },
                "exclude_domains": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Exclude domains from Tavily search.",
                },
            },
            "required": ["query"],
        },
        outputs={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "answer": {"type": "string"},
                "results": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "url": {"type": "string"},
                            "content": {"type": "string"},
                            "score": {"type": "number"},
                            "raw_content": {"type": "string"},
                        },
                    },
                },
            },
        },
    ),
    "generic_http_crawl": MarketCustomToolTemplate(
        adapter_key="generic_http_crawl",
        supported_integration_modes=("http_api",),
        supported_provider_ids=("firecrawl",),
        expected_env_var_names=("FIRECRAWL_API_KEY",),
        display_suffix="Crawl Tool",
        description=(
            "HTTP crawl tool that calls Firecrawl's official v2 /scrape endpoint using bearer authentication."
        ),
        category=MARKET_CUSTOM_TOOL_CATEGORY,
        tags=("market-generated", "market-crawl", "http", "firecrawl"),
        provider_type="http",
        url_template="https://api.firecrawl.dev/v2/scrape",
        http_method="POST",
        headers={
            "Authorization": "Bearer ${env.FIRECRAWL_API_KEY}",
            "Content-Type": "application/json",
        },
        body_template={
            "url": "${inputs.url}",
            "formats": "${inputs.formats}",
            "onlyMainContent": "${inputs.only_main_content}",
            "includeTags": "${inputs.include_tags}",
            "excludeTags": "${inputs.exclude_tags}",
            "headers": "${inputs.headers}",
            "waitFor": "${inputs.wait_for}",
        },
        inputs={
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "URL to scrape with Firecrawl.",
                },
                "formats": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": ["markdown", "html", "rawHtml", "links"],
                    },
                    "default": ["markdown"],
                    "description": "Requested output formats.",
                },
                "only_main_content": {
                    "type": "boolean",
                    "default": True,
                    "description": "Whether to focus on main page content.",
                },
                "include_tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional CSS selectors to include.",
                },
                "exclude_tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional CSS selectors to exclude.",
                },
                "headers": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                    "description": "Optional request headers passed through to Firecrawl.",
                },
                "wait_for": {
                    "type": "integer",
                    "description": "Optional wait time in milliseconds before capture.",
                },
            },
            "required": ["url"],
        },
        outputs={
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "data": {
                    "type": "object",
                    "properties": {
                        "markdown": {"type": "string"},
                        "html": {"type": "string"},
                        "rawHtml": {"type": "string"},
                        "links": {"type": "array", "items": {"type": "string"}},
                    },
                },
            },
        },
    ),
}

SUPPORTED_MARKET_CUSTOM_TOOL_ADAPTER_KEYS = frozenset(MARKET_CUSTOM_TOOL_TEMPLATES.keys())


def get_market_custom_tool_template(adapter_key: str | None) -> MarketCustomToolTemplate | None:
    normalized = str(adapter_key or "").strip()
    if not normalized:
        return None
    return MARKET_CUSTOM_TOOL_TEMPLATES.get(normalized)


__all__ = [
    "MARKET_CUSTOM_TOOL_CATEGORY",
    "MARKET_CUSTOM_TOOL_GENERATION_VERSION",
    "MARKET_CUSTOM_TOOL_TEMPLATES",
    "SUPPORTED_MARKET_CUSTOM_TOOL_ADAPTER_KEYS",
    "MarketCustomToolTemplate",
    "build_market_generated_tool_definition",
    "build_market_generated_tool_description",
    "build_market_generated_tool_display_name",
    "build_market_generated_tool_metadata",
    "build_market_generated_tool_name",
    "get_market_custom_tool_template",
]
