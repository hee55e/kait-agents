from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Literal, Mapping, Protocol, TypedDict

AI_VISUAL_IDENTITY_PROJECTION_VERSION: Literal["v1"] = "v1"
AI_VISUAL_IDENTITY_DIGEST_PREFIX = "kait.ai_visual_identity"

_CURSOR_TRAIL_STYLES: tuple[str, ...] = ("none", "soft", "ribbon", "spark", "scanline")
_CURSOR_RIPPLE_STYLES: tuple[str, ...] = ("ring", "pulse", "spark", "scanline")
_CURSOR_LABEL_MODES: tuple[str, ...] = ("initials", "name", "avatar")
_TRAIT_ARCHETYPES: tuple[str, ...] = (
    "Navigator",
    "Archivist",
    "Builder",
    "Sentinel",
    "Conductor",
    "Trickster",
)
_TRAIT_ELEMENTS: tuple[str, ...] = (
    "Circuit",
    "Solar",
    "Lunar",
    "Bloom",
    "Ocean",
    "Void",
    "Ember",
)
_TRAIT_AURAS: tuple[str, ...] = ("soft", "pulse", "scanline", "ribbon", "spark", "glitch")
_RARITY_BUCKETS: tuple[tuple[str, int], ...] = (
    ("common", 60),
    ("uncommon", 25),
    ("rare", 10),
    ("epic", 4),
    ("legendary", 1),
)

# Saturated accent candidates tuned for KAIT's dark shell.  The resolver rotates
# hue from the digest instead of mapping rarity or capability semantics to color.
_PALETTE_SATURATION = 72
_PALETTE_PRIMARY_LIGHTNESS = 54
_PALETTE_ACCENT_LIGHTNESS = 64
_PALETTE_GLOW_LIGHTNESS = 70

_HEX_PATTERN = re.compile(r"^#[0-9a-fA-F]{6}$")


class AIInstanceExistenceVerifier(Protocol):
    def __call__(self, ai_instance_id: str) -> bool: ...


class VisualIdentityTraits(TypedDict):
    rarity: str
    shiny: bool
    archetype: str
    element: str
    aura: str


@dataclass(frozen=True, slots=True)
class ResolvedSurfaceVisualIdentity:
    """Result of guarded browser surface identity fallback resolution."""

    identity: dict[str, object] | None
    source: Literal["bound_ai_id", "semantic_owner_id", "neutral"]
    ai_instance_id: str | None = None


@dataclass(frozen=True, slots=True)
class ResolvedOperatorVisualIdentity:
    """Result of guarded operator identity resolution."""

    identity: dict[str, object] | None
    source: Literal["operator_ai_id", "neutral", "system"]
    ai_instance_id: str | None = None


def normalize_ai_instance_id_for_visual_identity(ai_instance_id: object) -> str:
    """Normalize the canonical visual identity anchor without accepting empties."""

    text = str(ai_instance_id or "").strip()
    if not text:
        raise ValueError("ai_instance_id is required for AI visual identity projection")
    return text


def namespace_digest(ai_instance_id: object, namespace: str) -> bytes:
    """Return the SSOT namespace/version digest for a visual identity facet."""

    normalized_ai_id = normalize_ai_instance_id_for_visual_identity(ai_instance_id)
    normalized_namespace = str(namespace or "").strip()
    if not normalized_namespace:
        raise ValueError("namespace is required for AI visual identity projection")
    seed = f"{AI_VISUAL_IDENTITY_DIGEST_PREFIX}.{normalized_namespace}:{normalized_ai_id}".encode("utf-8")
    return hashlib.sha256(seed).digest()


def _byte(digest: bytes, index: int) -> int:
    return digest[index % len(digest)]


def _pick(options: tuple[str, ...], digest: bytes, index: int = 0) -> str:
    return options[_byte(digest, index) % len(options)]


def _weighted_pick(weighted_options: tuple[tuple[str, int], ...], digest: bytes, index: int = 0) -> str:
    roll = _byte(digest, index) % sum(weight for _, weight in weighted_options)
    cursor = 0
    for value, weight in weighted_options:
        cursor += weight
        if roll < cursor:
            return value
    return weighted_options[-1][0]


def _hsl_to_rgb(hue: float, saturation: float, lightness: float) -> tuple[int, int, int]:
    chroma = (1 - abs((2 * lightness) - 1)) * saturation
    hue_prime = (hue % 360) / 60
    x = chroma * (1 - abs((hue_prime % 2) - 1))
    red = green = blue = 0.0
    if 0 <= hue_prime < 1:
        red, green, blue = chroma, x, 0
    elif 1 <= hue_prime < 2:
        red, green, blue = x, chroma, 0
    elif 2 <= hue_prime < 3:
        red, green, blue = 0, chroma, x
    elif 3 <= hue_prime < 4:
        red, green, blue = 0, x, chroma
    elif 4 <= hue_prime < 5:
        red, green, blue = x, 0, chroma
    elif 5 <= hue_prime < 6:
        red, green, blue = chroma, 0, x
    match = lightness - chroma / 2
    return (
        round((red + match) * 255),
        round((green + match) * 255),
        round((blue + match) * 255),
    )


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return "#" + "".join(f"{max(0, min(255, channel)):02x}" for channel in rgb)


def _hsl_hex(hue: int, saturation_percent: int, lightness_percent: int) -> str:
    return _rgb_to_hex(_hsl_to_rgb(hue, saturation_percent / 100, lightness_percent / 100))


def _relative_luminance(hex_color: str) -> float:
    if not _HEX_PATTERN.match(hex_color):
        raise ValueError(f"invalid hex color: {hex_color!r}")
    channels = [int(hex_color[index : index + 2], 16) / 255 for index in (1, 3, 5)]

    def _linearize(channel: float) -> float:
        if channel <= 0.04045:
            return channel / 12.92
        return ((channel + 0.055) / 1.055) ** 2.4

    red, green, blue = (_linearize(channel) for channel in channels)
    return (0.2126 * red) + (0.7152 * green) + (0.0722 * blue)


def contrast_ratio(foreground: str, background: str) -> float:
    lighter = max(_relative_luminance(foreground), _relative_luminance(background))
    darker = min(_relative_luminance(foreground), _relative_luminance(background))
    return (lighter + 0.05) / (darker + 0.05)


def _derive_palette(ai_instance_id: str) -> dict[str, str]:
    digest = namespace_digest(ai_instance_id, "palette.v1")
    hue = int.from_bytes(digest[0:2], "big") % 360
    accent_hue = (hue + 35 + (_byte(digest, 2) % 49)) % 360
    glow_hue = (hue + 305 + (_byte(digest, 3) % 43)) % 360
    palette = {
        "primary": _hsl_hex(hue, _PALETTE_SATURATION, _PALETTE_PRIMARY_LIGHTNESS),
        "accent": _hsl_hex(accent_hue, _PALETTE_SATURATION, _PALETTE_ACCENT_LIGHTNESS),
        "glow": _hsl_hex(glow_hue, _PALETTE_SATURATION, _PALETTE_GLOW_LIGHTNESS),
        # Phase 1 uses a stable text color that clears WCAG AA on the dark shell.
        "contrast": "#ffffff",
    }
    if contrast_ratio(palette["contrast"], "#0b1020") < 4.5:
        palette["contrast"] = "#0b1020"
    return palette


def _derive_cursor(ai_instance_id: str, *, halo_color: str) -> dict[str, str]:
    digest = namespace_digest(ai_instance_id, "cursor.v1")
    return {
        "body": "high_contrast_pointer",
        "haloColor": halo_color,
        "trailStyle": _pick(_CURSOR_TRAIL_STYLES, digest, 0),
        "clickRippleStyle": _pick(_CURSOR_RIPPLE_STYLES, digest, 1),
        "labelMode": _pick(_CURSOR_LABEL_MODES, digest, 2),
    }


def _derive_traits(ai_instance_id: str) -> VisualIdentityTraits:
    digest = namespace_digest(ai_instance_id, "traits.v1")
    return {
        "rarity": _weighted_pick(_RARITY_BUCKETS, digest, 0),
        "shiny": int.from_bytes(digest[1:3], "big") % 100 == 0,
        "archetype": _pick(_TRAIT_ARCHETYPES, digest, 3),
        "element": _pick(_TRAIT_ELEMENTS, digest, 4),
        "aura": _pick(_TRAIT_AURAS, digest, 5),
    }


def _derive_fingerprint(ai_instance_id: str, traits: Mapping[str, object]) -> dict[str, str]:
    digest = namespace_digest(ai_instance_id, "fingerprint.v1")
    short_code = hashlib.sha256(digest).hexdigest()[:6].upper()
    archetype = str(traits.get("archetype") or "AI")
    element = str(traits.get("element") or "Identity")
    return {
        "shortCode": short_code,
        "label": f"{archetype}-{element}-{short_code}",
    }


def _merge_mapping(base: Mapping[str, object], override: object) -> dict[str, object]:
    if not isinstance(override, Mapping):
        return dict(base)
    merged: dict[str, object] = dict(base)
    for raw_key, value in override.items():
        key = str(raw_key)
        if value is None:
            continue
        current_value = merged.get(key)
        if isinstance(value, Mapping) and isinstance(current_value, Mapping):
            current_mapping = {str(nested_key): nested_value for nested_key, nested_value in current_value.items()}
            merged[key] = _merge_mapping(current_mapping, value)
        else:
            merged[key] = value
    return merged


def derive_ai_visual_identity(
    ai_instance_id: object,
    *,
    override: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Derive the public AiVisualIdentity projection from AIInstance.ai_instance_id.

    The returned shape is aesthetic/personality-only.  It must not be used as an
    auth, permission, session-scope, capability, or quality authority.
    """

    normalized_ai_id = normalize_ai_instance_id_for_visual_identity(ai_instance_id)
    palette = _derive_palette(normalized_ai_id)
    cursor = _derive_cursor(normalized_ai_id, halo_color=palette["glow"])
    traits = _derive_traits(normalized_ai_id)
    identity: dict[str, object] = {
        "ai_instance_id": normalized_ai_id,
        "version": AI_VISUAL_IDENTITY_PROJECTION_VERSION,
        "source": {
            "anchor": "ai_instance_id",
            "default_projection_version": AI_VISUAL_IDENTITY_PROJECTION_VERSION,
            "has_override": bool(override),
        },
        "palette": palette,
        "cursor": cursor,
        "traits": traits,
        "fingerprint": _derive_fingerprint(normalized_ai_id, traits),
    }
    if override:
        # Phase 1 has no DB persistence, but keeping the merge pure lets future
        # explicit overrides compose without mutating root anchors.
        overridable = {key: override.get(key) for key in ("palette", "cursor", "traits") if key in override}
        identity = _merge_mapping(identity, overridable)
        identity["source"] = {
            **identity["source"],
            "has_override": True,
        }
    return identity


def _verified_ai_id(candidate: object, verifier: AIInstanceExistenceVerifier | None) -> str | None:
    try:
        normalized = normalize_ai_instance_id_for_visual_identity(candidate)
    except ValueError:
        return None
    if verifier is not None and not verifier(normalized):
        return None
    return normalized


def resolve_ai_owned_surface_visual_identity(
    *,
    bound_ai_id: object = None,
    authority_owner_kind: object = None,
    semantic_owner_id: object = None,
    ai_instance_exists: AIInstanceExistenceVerifier | None = None,
) -> ResolvedSurfaceVisualIdentity:
    """Resolve browser surface accent identity without trusting owner_profile_id.

    `owner_profile_id` is intentionally not accepted.  Bound AI wins after
    AIInstance verification.  Owner fallback is allowed only for ai-owned surfaces
    with a verified `semantic_owner_id`; everything else fails closed to neutral.
    """

    verified_bound_id = _verified_ai_id(bound_ai_id, ai_instance_exists)
    if verified_bound_id is not None:
        return ResolvedSurfaceVisualIdentity(
            identity=derive_ai_visual_identity(verified_bound_id),
            source="bound_ai_id",
            ai_instance_id=verified_bound_id,
        )

    owner_kind = str(authority_owner_kind or "").strip().lower()
    if owner_kind == "ai_owned":
        verified_owner_id = _verified_ai_id(semantic_owner_id, ai_instance_exists)
        if verified_owner_id is not None:
            return ResolvedSurfaceVisualIdentity(
                identity=derive_ai_visual_identity(verified_owner_id),
                source="semantic_owner_id",
                ai_instance_id=verified_owner_id,
            )

    return ResolvedSurfaceVisualIdentity(identity=None, source="neutral", ai_instance_id=None)


def resolve_operator_visual_identity(
    *,
    operator_kind: object,
    operator_ai_id: object = None,
    ai_instance_exists: AIInstanceExistenceVerifier | None = None,
) -> ResolvedOperatorVisualIdentity:
    """Resolve current operator cursor identity with fail-closed AI verification."""

    normalized_operator_kind = str(operator_kind or "").strip().lower()
    if normalized_operator_kind == "ai":
        verified_operator_id = _verified_ai_id(operator_ai_id, ai_instance_exists)
        if verified_operator_id is not None:
            return ResolvedOperatorVisualIdentity(
                identity=derive_ai_visual_identity(verified_operator_id),
                source="operator_ai_id",
                ai_instance_id=verified_operator_id,
            )
        return ResolvedOperatorVisualIdentity(identity=None, source="neutral", ai_instance_id=None)
    if normalized_operator_kind == "system":
        return ResolvedOperatorVisualIdentity(identity=None, source="system", ai_instance_id=None)
    return ResolvedOperatorVisualIdentity(identity=None, source="neutral", ai_instance_id=None)
