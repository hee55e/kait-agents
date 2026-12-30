from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


MANIFEST_SCHEMA_VERSION = "market.product_manifest.v0"
INDEX_SCHEMA_VERSION = "market.catalog_index.v0"

_INDEX_REQUIRED_KEYS = {
    "schema_version",
    "generated_at",
    "manifest_schema_version",
    "manifest_schema_path",
    "total_products",
    "products",
}
_INDEX_PRODUCT_REQUIRED_KEYS = {
    "product_id",
    "slug",
    "name",
    "product_kind",
    "status",
    "visibility",
    "verification_tier",
    "provider_name",
    "categories",
    "capability_tags",
    "pricing_status",
    "display_summary",
    "connector_supported",
    "prebuilt_tool_supported",
}
_MEDIA_SUMMARY_KEYS = {"logo", "hero_image", "has_demo_video"}
_IMAGE_MEDIA_KEYS = {"media_type", "url", "alt", "width", "height", "source_url", "trust_level"}


class CatalogLoadError(RuntimeError):
    """Raised when the file-backed market catalog is unavailable or malformed."""


@dataclass(frozen=True, slots=True)
class CatalogSnapshot:
    index_payload: dict[str, Any]
    index_products: tuple[dict[str, Any], ...]
    index_by_slug: dict[str, dict[str, Any]]
    manifests_by_slug: dict[str, dict[str, Any]]
    manifests_by_product_id: dict[str, dict[str, Any]]


def get_repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def get_market_catalog_root() -> Path:
    return get_repo_root() / "market_catalog"


def _load_json_file(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise CatalogLoadError(f"Market catalog asset is missing: {path}") from exc
    except json.JSONDecodeError as exc:
        raise CatalogLoadError(f"Market catalog asset is not valid JSON: {path}: {exc}") from exc
    except OSError as exc:
        raise CatalogLoadError(f"Market catalog asset could not be read: {path}: {exc}") from exc


def _expect_object(value: Any, context: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise CatalogLoadError(f"{context} must be a JSON object")
    return value


def _expect_non_empty_string(value: Any, context: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CatalogLoadError(f"{context} must be a non-empty string")
    return value


def _expect_string_list(value: Any, context: str) -> list[str]:
    if not isinstance(value, list):
        raise CatalogLoadError(f"{context} must be a list")
    result: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise CatalogLoadError(f"{context}[{index}] must be a non-empty string")
        result.append(item)
    return result


def _expect_bool(value: Any, context: str) -> bool:
    if not isinstance(value, bool):
        raise CatalogLoadError(f"{context} must be a boolean")
    return value


def _expect_optional_positive_int(value: Any, context: str) -> int | None:
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise CatalogLoadError(f"{context} must be a positive integer or null")
    return value


def _validate_image_media(raw_media: Any, *, context: str) -> dict[str, Any] | None:
    if raw_media is None:
        return None
    media = _expect_object(raw_media, context)
    extras = sorted(media.keys() - _IMAGE_MEDIA_KEYS)
    if extras:
        raise CatalogLoadError(f"{context} contains unsupported keys: {', '.join(extras)}")
    missing = sorted({"media_type", "url", "alt", "source_url", "trust_level"} - media.keys())
    if missing:
        raise CatalogLoadError(f"{context} is missing required keys: {', '.join(missing)}")
    validated = {
        "media_type": _expect_non_empty_string(media.get("media_type"), f"{context}.media_type"),
        "url": _expect_non_empty_string(media.get("url"), f"{context}.url"),
        "alt": _expect_non_empty_string(media.get("alt"), f"{context}.alt"),
        "width": _expect_optional_positive_int(media.get("width"), f"{context}.width"),
        "height": _expect_optional_positive_int(media.get("height"), f"{context}.height"),
        "source_url": _expect_non_empty_string(media.get("source_url"), f"{context}.source_url"),
        "trust_level": _expect_non_empty_string(media.get("trust_level"), f"{context}.trust_level"),
    }
    if validated["media_type"] != "image":
        raise CatalogLoadError(f"{context}.media_type must be 'image'")
    return validated


def _validate_media_summary(raw_media: Any, *, context: str) -> dict[str, Any] | None:
    if raw_media is None:
        return None
    media = _expect_object(raw_media, context)
    extras = sorted(media.keys() - _MEDIA_SUMMARY_KEYS)
    if extras:
        raise CatalogLoadError(f"{context} contains unsupported keys: {', '.join(extras)}")
    has_demo_video = media.get("has_demo_video")
    if not isinstance(has_demo_video, bool):
        raise CatalogLoadError(f"{context}.has_demo_video must be a boolean")
    return {
        "logo": _validate_image_media(media.get("logo"), context=f"{context}.logo"),
        "hero_image": _validate_image_media(media.get("hero_image"), context=f"{context}.hero_image"),
        "has_demo_video": has_demo_video,
    }


def _validate_index_product(raw_product: Any, *, position: int) -> dict[str, Any]:
    product = _expect_object(raw_product, f"catalog_index.products[{position}]")
    missing = sorted(_INDEX_PRODUCT_REQUIRED_KEYS - product.keys())
    if missing:
        raise CatalogLoadError(
            f"catalog_index.products[{position}] is missing required keys: {', '.join(missing)}"
        )
    validated = {
        "product_id": _expect_non_empty_string(product.get("product_id"), f"catalog_index.products[{position}].product_id"),
        "slug": _expect_non_empty_string(product.get("slug"), f"catalog_index.products[{position}].slug"),
        "name": _expect_non_empty_string(product.get("name"), f"catalog_index.products[{position}].name"),
        "product_kind": _expect_non_empty_string(
            product.get("product_kind"), f"catalog_index.products[{position}].product_kind"
        ),
        "status": _expect_non_empty_string(product.get("status"), f"catalog_index.products[{position}].status"),
        "visibility": _expect_non_empty_string(
            product.get("visibility"), f"catalog_index.products[{position}].visibility"
        ),
        "verification_tier": _expect_non_empty_string(
            product.get("verification_tier"), f"catalog_index.products[{position}].verification_tier"
        ),
        "provider_name": _expect_non_empty_string(
            product.get("provider_name"), f"catalog_index.products[{position}].provider_name"
        ),
        "categories": _expect_string_list(product.get("categories"), f"catalog_index.products[{position}].categories"),
        "capability_tags": _expect_string_list(
            product.get("capability_tags"),
            f"catalog_index.products[{position}].capability_tags",
        ),
        "pricing_status": _expect_non_empty_string(
            product.get("pricing_status"), f"catalog_index.products[{position}].pricing_status"
        ),
        "display_summary": _expect_non_empty_string(
            product.get("display_summary"), f"catalog_index.products[{position}].display_summary"
        ),
        "connector_supported": _expect_bool(
            product.get("connector_supported"),
            f"catalog_index.products[{position}].connector_supported",
        ),
        "prebuilt_tool_supported": _expect_bool(
            product.get("prebuilt_tool_supported"),
            f"catalog_index.products[{position}].prebuilt_tool_supported",
        ),
    }
    tags = product.get("tags")
    if tags is not None:
        validated["tags"] = _expect_string_list(tags, f"catalog_index.products[{position}].tags")
    media = product.get("media")
    if media is not None:
        validated["media"] = _validate_media_summary(
            media,
            context=f"catalog_index.products[{position}].media",
        )
    return validated


def _validate_index_payload(raw_payload: Any) -> dict[str, Any]:
    payload = _expect_object(raw_payload, "catalog_index")
    missing = sorted(_INDEX_REQUIRED_KEYS - payload.keys())
    if missing:
        raise CatalogLoadError(f"catalog_index is missing required keys: {', '.join(missing)}")
    if payload.get("schema_version") != INDEX_SCHEMA_VERSION:
        raise CatalogLoadError(
            f"catalog_index.schema_version must be '{INDEX_SCHEMA_VERSION}'"
        )
    _expect_non_empty_string(payload.get("generated_at"), "catalog_index.generated_at")
    if payload.get("manifest_schema_version") != MANIFEST_SCHEMA_VERSION:
        raise CatalogLoadError(
            f"catalog_index.manifest_schema_version must be '{MANIFEST_SCHEMA_VERSION}'"
        )
    _expect_non_empty_string(payload.get("manifest_schema_path"), "catalog_index.manifest_schema_path")
    total_products = payload.get("total_products")
    if not isinstance(total_products, int) or total_products < 0:
        raise CatalogLoadError("catalog_index.total_products must be a non-negative integer")
    raw_products = payload.get("products")
    if not isinstance(raw_products, list):
        raise CatalogLoadError("catalog_index.products must be a list")
    products = [_validate_index_product(item, position=index) for index, item in enumerate(raw_products)]
    if total_products != len(products):
        raise CatalogLoadError(
            "catalog_index.total_products must match the number of products in catalog_index.products"
        )
    validated = dict(payload)
    validated["products"] = products
    return validated


def load_catalog_index(catalog_root: Path | None = None) -> dict[str, Any]:
    root = catalog_root or get_market_catalog_root()
    index_path = root / "generated" / "catalog_index.json"
    return _validate_index_payload(_load_json_file(index_path))


def load_product_manifests(catalog_root: Path | None = None) -> tuple[dict[str, Any], ...]:
    root = catalog_root or get_market_catalog_root()
    products_root = root / "products"
    manifest_paths = sorted(products_root.glob("*.json"))
    if not manifest_paths:
        raise CatalogLoadError(f"No market product manifests found in {products_root}")

    manifests: list[dict[str, Any]] = []
    seen_product_ids: dict[str, Path] = {}
    seen_slugs: dict[str, Path] = {}
    for path in manifest_paths:
        manifest = _expect_object(_load_json_file(path), f"manifest[{path.name}]")
        if manifest.get("schema_version") != MANIFEST_SCHEMA_VERSION:
            raise CatalogLoadError(f"Manifest {path} has unsupported schema_version")
        product_id = _expect_non_empty_string(manifest.get("product_id"), f"manifest[{path.name}].product_id")
        slug = _expect_non_empty_string(manifest.get("slug"), f"manifest[{path.name}].slug")
        if product_id in seen_product_ids:
            raise CatalogLoadError(
                f"Duplicate market product_id '{product_id}' in {path} and {seen_product_ids[product_id]}"
            )
        if slug in seen_slugs:
            raise CatalogLoadError(f"Duplicate market slug '{slug}' in {path} and {seen_slugs[slug]}")
        seen_product_ids[product_id] = path
        seen_slugs[slug] = path
        manifests.append(manifest)
    return tuple(manifests)


def load_catalog_snapshot(catalog_root: Path | None = None) -> CatalogSnapshot:
    index_payload = load_catalog_index(catalog_root)
    manifests = load_product_manifests(catalog_root)

    manifests_by_slug: dict[str, dict[str, Any]] = {}
    manifests_by_product_id: dict[str, dict[str, Any]] = {}
    for manifest in manifests:
        manifests_by_slug[manifest["slug"]] = manifest
        manifests_by_product_id[manifest["product_id"]] = manifest

    index_products = tuple(index_payload["products"])
    index_by_slug: dict[str, dict[str, Any]] = {}
    seen_index_product_ids: set[str] = set()
    for product in index_products:
        slug = product["slug"]
        product_id = product["product_id"]
        manifest = manifests_by_slug.get(slug)
        if manifest is None:
            raise CatalogLoadError(f"catalog_index references slug '{slug}' but no manifest exists for it")
        if manifest.get("product_id") != product_id:
            raise CatalogLoadError(
                f"catalog_index product_id mismatch for slug '{slug}': "
                f"index={product_id} manifest={manifest.get('product_id')}"
            )
        if slug in index_by_slug:
            raise CatalogLoadError(f"catalog_index contains duplicate slug '{slug}'")
        if product_id in seen_index_product_ids:
            raise CatalogLoadError(f"catalog_index contains duplicate product_id '{product_id}'")
        index_by_slug[slug] = product
        seen_index_product_ids.add(product_id)

    if len(index_products) != len(manifests):
        raise CatalogLoadError(
            "catalog_index product count must match the number of manifest files; "
            "rebuild market_catalog/generated/catalog_index.json"
        )

    missing_from_index = sorted(set(manifests_by_slug) - set(index_by_slug))
    if missing_from_index:
        raise CatalogLoadError(
            "catalog_index is missing manifest slugs: " + ", ".join(missing_from_index)
        )

    return CatalogSnapshot(
        index_payload=index_payload,
        index_products=index_products,
        index_by_slug=index_by_slug,
        manifests_by_slug=manifests_by_slug,
        manifests_by_product_id=manifests_by_product_id,
    )
