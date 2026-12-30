from __future__ import annotations

import base64
import io
from typing import Any


MAX_STATIC_SVG_BYTES = 2 * 1024 * 1024


def validate_static_svg_bytes(image_data: bytes) -> dict[str, Any]:
    """Admit a bounded static vector subset without rewriting provider bytes.

    Not a general SVG sanitizer/rasterizer. Unknown/active/CSS/raster content
    fails closed, including legacy SVG at delivery. Original bytes stay intact.
    """
    import re
    import math
    from defusedxml.ElementTree import iterparse

    if not image_data or len(image_data) > MAX_STATIC_SVG_BYTES:
        raise ValueError("SVG exceeds the 2MiB static-vector admission limit")
    text = image_data.decode("utf-8-sig", errors="strict")
    declaration = re.match(r"<\?xml\s+[^?]*\?>", text)
    if declaration:
        encoding = re.search(r'''encoding\s*=\s*["']([^"']+)["']''', declaration.group())
        if encoding and encoding.group(1).lower() not in {"utf-8", "utf8"}:
            raise ValueError("SVG must be UTF-8")
    elements = {"svg", "g", "defs", "title", "desc", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "text", "tspan", "linearGradient", "radialGradient", "stop", "clipPath"}
    numbers = {"x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r", "rx", "ry", "fx", "fy", "width", "height", "stroke-width", "stroke-miterlimit", "stroke-dashoffset", "opacity", "fill-opacity", "stroke-opacity", "stop-opacity", "offset", "font-size", "letter-spacing"}
    lists = {"viewBox", "points", "stroke-dasharray", "dx", "dy"}
    enums = {"fill-rule": {"nonzero", "evenodd"}, "clip-rule": {"nonzero", "evenodd"}, "stroke-linecap": {"butt", "round", "square"}, "stroke-linejoin": {"miter", "round", "bevel"}, "text-anchor": {"start", "middle", "end"}, "dominant-baseline": {"auto", "middle", "central", "hanging", "alphabetic"}, "gradientUnits": {"userSpaceOnUse", "objectBoundingBox"}, "clipPathUnits": {"userSpaceOnUse", "objectBoundingBox"}, "spreadMethod": {"pad", "reflect", "repeat"}, "font-style": {"normal", "italic", "oblique"}, "vector-effect": {"none", "non-scaling-stroke"}, "{http://www.w3.org/XML/1998/namespace}space": {"default", "preserve"}, "version": {"1.0", "1.1", "2.0"}}
    ns = "{http://www.w3.org/2000/svg}"
    ids: dict[str, str] = {}
    references: list[tuple[str, str]] = []
    count = depth = pending_namespaces = 0
    root = None
    number_pattern = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
    def finite_number(value: str) -> bool:
        return bool(re.fullmatch(number_pattern, value)) and math.isfinite(float(value)) and abs(float(value)) <= 1_000_000
    try:
        for event, element in iterparse(io.BytesIO(image_data), events=("start", "end", "pi", "start-ns"), forbid_dtd=True, forbid_entities=True, forbid_external=True):
            if event == "start-ns":
                pending_namespaces += 1
                if pending_namespaces > 64:
                    raise ValueError("SVG namespace declaration budget exceeded")
                continue
            if event == "pi":
                raise ValueError("SVG processing instructions are forbidden")
            if event == "end":
                depth -= 1
                continue
            count += 1; depth += 1
            if count > 10000 or depth > 64 or len(element.attrib) + pending_namespaces > 64:
                raise ValueError("SVG structure exceeds admission limits")
            pending_namespaces = 0
            if not element.tag.startswith(ns) or element.tag[len(ns):] not in elements:
                raise ValueError("SVG contains unsupported elements")
            tag = element.tag[len(ns):]
            if root is None:
                root = element
                if tag != "svg":
                    raise ValueError("SVG root is required")
            for key, value in element.attrib.items():
                valid = False
                if key == "id":
                    valid = bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", value)) and value not in ids
                    if valid: ids[value] = tag
                elif key in numbers:
                    unitless = re.sub(r"(?:px|pt|em|%)$", "", value)
                    valid = finite_number(unitless)
                    if key in {"width", "height", "r", "rx", "ry"}:
                        valid = valid and float(unitless) >= 0
                elif key in lists:
                    values = re.split(r"[\s,]+", value.strip())
                    valid = bool(values) and all(finite_number(v) for v in values)
                    if key == "viewBox":
                        valid = valid and len(values) == 4 and float(values[2]) > 0 and float(values[3]) > 0
                    elif key == "stroke-dasharray" and value == "none":
                        valid = True
                elif key == "d":
                    valid = bool(re.fullmatch(r"[MmZzLlHhVvCcSsQqTtAa0-9eE+.,\s-]*", value))
                elif key in {"transform", "gradientTransform"}:
                    valid = bool(re.fullmatch(r"\s*(?:(?:matrix|translate|scale|rotate|skewX|skewY)\([0-9eE+.,\s-]+\)\s*)+", value))
                elif key in {"fill", "stroke", "stop-color", "color", "clip-path"}:
                    local = re.fullmatch(r"url\(#([A-Za-z_][A-Za-z0-9_.-]*)\)", value)
                    if local:
                        references.append((key, local.group(1))); valid = key in {"fill", "stroke", "clip-path"}
                    elif key == "clip-path":
                        valid = value == "none"
                    else:
                        valid = bool(re.fullmatch(r"#[0-9a-fA-F]{3,8}|[A-Za-z]+|(?:rgb|rgba|hsl|hsla)\([0-9+.,%\s-]+\)", value))
                elif key in enums:
                    valid = value in enums[key]
                elif key == "font-weight":
                    valid = value in {"normal", "bold", "bolder", "lighter", *(str(n) for n in range(100, 1000, 100))}
                elif key == "font-family":
                    valid = bool(re.fullmatch(r'''[A-Za-z0-9 ,_'"-]{1,128}''', value))
                elif key == "preserveAspectRatio":
                    valid = bool(re.fullmatch(r"(?:none|x(?:Min|Mid|Max)Y(?:Min|Mid|Max))(?: (?:meet|slice))?", value))
                if not valid:
                    raise ValueError("SVG contains unsupported attributes or values")
        for key, ref in references:
            if ids.get(ref) not in ({"clipPath"} if key == "clip-path" else {"linearGradient", "radialGradient"}):
                raise ValueError("SVG has an invalid local definition reference")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Invalid static SVG document") from exc
    if root is None:
        raise ValueError("SVG root is required")
    return dict(root.attrib)


def resolve_image_format(image_data: bytes, mime_type: str | None, allowed_extensions: set[str]) -> str:
    if str(mime_type or "").split(";", 1)[0].strip().lower() == "image/svg+xml":
        validate_static_svg_bytes(image_data)
        return "svg"
    from PIL import Image

    with Image.open(io.BytesIO(image_data)) as img:
        img_format = img.format.lower() if img.format else "png"

    if not img_format or img_format == "none":
        if mime_type and "/" in mime_type:
            img_format = mime_type.split("/")[-1]
        else:
            img_format = "png"

    if f".{img_format}" not in allowed_extensions:
        img_format = "png"
    return img_format


def extract_image_info(image_data: bytes) -> dict[str, Any]:
    if image_data.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"<"):
        attributes = validate_static_svg_bytes(image_data)
        import re
        dimensions = [attributes.get("width", ""), attributes.get("height", "")]
        if not all(re.fullmatch(r"\d+(?:\.\d+)?", v) for v in dimensions):
            view_box = re.split(r"[ ,]+", attributes.get("viewBox", "").strip())
            dimensions = view_box[2:] if len(view_box) == 4 else ["0", "0"]
        return {"width": int(float(dimensions[0])), "height": int(float(dimensions[1])), "format": "SVG", "mode": "vector", "file_size": len(image_data)}
    from PIL import Image

    with Image.open(io.BytesIO(image_data)) as img:
        width, height = img.size
        format_type = img.format
        mode = img.mode

    return {
        "width": width,
        "height": height,
        "format": format_type,
        "mode": mode,
        "file_size": len(image_data),
    }


def build_thumbnail_bytes(
    image_data: bytes,
    *,
    max_edge: int = 512,
    output_format: str = "webp",
    quality: int | None = None,
    lossless: bool = False,
    resampling: str = "lanczos",
) -> tuple[bytes, str]:
    """Downscale image bytes to a bounded edge and encode them.

    ``quality``/``lossless``/``resampling`` exist for display-size derivatives.
    Omitting them keeps the original gallery-thumbnail behaviour.

    ``bilinear`` is the right choice for a large single-step reduction of flat
    illustration art: PIL scales the filter support with the reduction ratio, so
    it behaves as an area average, while ``lanczos`` leaves visible ringing
    halos along high-contrast edges that survive into the painted result.
    """
    from PIL import Image, ImageOps

    normalized_format = str(output_format or "webp").strip().lower()
    if normalized_format not in {"webp", "jpeg", "png"}:
        normalized_format = "webp"

    with Image.open(io.BytesIO(image_data)) as img:
        image = ImageOps.exif_transpose(img)
        thumbnail = image.copy()
        resampling_enum = getattr(Image, "Resampling", Image)
        filter_map = {
            "lanczos": getattr(resampling_enum, "LANCZOS", Image.LANCZOS),
            "bilinear": getattr(resampling_enum, "BILINEAR", Image.BILINEAR),
            "box": getattr(resampling_enum, "BOX", Image.BOX),
            "hamming": getattr(resampling_enum, "HAMMING", Image.HAMMING),
        }
        chosen_filter = filter_map.get(str(resampling).strip().lower(), filter_map["lanczos"])
        thumbnail.thumbnail((max_edge, max_edge), chosen_filter)

        if normalized_format == "jpeg":
            if thumbnail.mode not in {"RGB", "L"}:
                thumbnail = thumbnail.convert("RGB")
            save_format = "JPEG"
            mime_type = "image/jpeg"
            save_kwargs = {"quality": quality if quality is not None else 85, "optimize": True}
        elif normalized_format == "png":
            if thumbnail.mode not in {"RGB", "RGBA", "L", "LA"}:
                thumbnail = thumbnail.convert("RGBA")
            save_format = "PNG"
            mime_type = "image/png"
            save_kwargs = {"optimize": True}
        else:
            if thumbnail.mode not in {"RGB", "RGBA"}:
                thumbnail = thumbnail.convert("RGBA" if "A" in thumbnail.getbands() else "RGB")
            save_format = "WEBP"
            mime_type = "image/webp"
            if lossless:
                save_kwargs = {"lossless": True, "quality": 100, "method": 6}
            else:
                save_kwargs = {"quality": quality if quality is not None else 82, "method": 6}

        buffer = io.BytesIO()
        thumbnail.save(buffer, format=save_format, **save_kwargs)
        return buffer.getvalue(), mime_type


def encode_base64_if_needed(image_data: bytes, include_base64: bool) -> str | None:
    if not include_base64:
        return None
    return base64.b64encode(image_data).decode("utf-8")
