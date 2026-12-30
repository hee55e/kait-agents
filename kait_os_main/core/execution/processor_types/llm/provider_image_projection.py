"""Request-only aging of superseded Computer Use observations.

Full pixels and asset locators remain in runtime/canonical messages. Only proven
CU observation parts on detached tool messages are eligible; user references,
zoom crops and the recent observation window are never reduced here.
"""
from __future__ import annotations

from kait_os_main.core.common.handlers.multimodal_parts.execution.image import (
    ImageNormalizationError,
    prepare_base64_image_for_provider,
)
from kait_os_main.schemas.message import Message

# Internal request-local resolved policy, not a persisted processor setting.
HISTORY_IMAGE_PROJECTION_CONFIG_KEY = "_resolved_history_image_projection"


def project_historical_observation_images(
    messages: list[Message], *, image_config: dict[str, object],
) -> None:
    """Apply the existing recent-count/old-dimension policy without dropping parts.

    Call after local-asset resolution so persisted reference-first observations
    and inline live-loop increments share the same pixel boundary. Failure keeps
    the original part; ordinary asset validation still owns invalid-image policy.
    This function changes only the caller's already detached working messages.
    """
    recent = image_config.get("image_limit", 10)
    dimension = image_config.get("old_image_max_dimension", 512)
    if not isinstance(recent, int) or isinstance(recent, bool) or recent <= 0:
        return
    if image_config.get("resize_old_images", True) is not True:
        # Do not turn the history omission option into semantic erasure of a
        # running tool sequence. Explicitly disabled resize means no aging here.
        return
    if not isinstance(dimension, int) or isinstance(dimension, bool) or not 64 <= dimension <= 2048:
        return

    locations: list[tuple[Message, int]] = []
    for message in messages:
        if message.role != "tool" or not isinstance(message.content, list):
            continue
        for index, part in enumerate(message.content):
            if not isinstance(part, dict) or part.get("type") != "image_url":
                continue
            frame = part.get("coordinate_frame")
            frame_id = part.get("basis_frame_id")
            if not isinstance(frame_id, str) or not frame_id or not isinstance(frame, dict):
                continue
            if frame.get("frame_id") != frame_id or not part.get("asset_ref"):
                continue
            locations.append((message, index))

    # Request-local sharing saves repeated decoding without retaining source
    # image bodies in a process-global cache or carrying images across requests.
    derivatives: dict[str, str | None] = {}
    for message, index in locations[:-recent]:
        part = message.content[index]
        image = part.get("image_url")
        url = image.get("url") if isinstance(image, dict) else None
        if not isinstance(url, str) or not url.startswith("data:image/"):
            continue
        if url not in derivatives:
            try:
                payload, mime = prepare_base64_image_for_provider(url, max_long_edge=dimension)
                derivative = f"data:{mime};base64,{payload}"
                # A size policy must never inflate an already small encoding.
                derivatives[url] = derivative if len(derivative) < len(url) else None
            except ImageNormalizationError:
                derivatives[url] = None
        derivative = derivatives[url]
        if not derivative or derivative == url:
            continue
        replacement = dict(part)
        replacement["image_url"] = {
            **image, "url": derivative, "detail": "low",
            "mime_type": derivative.split(";", 1)[0][5:],
        }
        # Preserve original geometry as provenance, not current input authority.
        replacement["historical_observation_projection"] = {
            "max_dimension": dimension, "original_asset_ref": part["asset_ref"],
        }
        message.content[index] = replacement
        message.content.append({
            "type": "text",
            "text": (
                f"[Historical observation {part['basis_frame_id']}: reduced preview, "
                f"not a current coordinate basis. Full image: {part['asset_ref']}]"
            ),
        })
