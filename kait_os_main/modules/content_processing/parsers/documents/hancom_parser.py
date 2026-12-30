from __future__ import annotations

import io
import re
import struct
import zlib
from pathlib import PurePosixPath
from typing import Any
from zipfile import BadZipFile, ZipFile

from defusedxml import ElementTree as DefusedElementTree

from ..base import ParserResult, safe_decode_bytes

_HWP_MIME = "application/haansofthwp"
_HWPX_MIME = "application/haansofthwpx"
_OLE_SIGNATURE = bytes.fromhex("D0CF11E0A1B11AE1")
_MAX_HWP_FILE_HEADER_SIZE = 4 * 1024
_MAX_HWP_RECORD_SIZE = 16 * 1024 * 1024
_MAX_HWP_RAW_STREAM_SIZE = 64 * 1024 * 1024
_MAX_HWP_DECOMPRESSED_STREAM_SIZE = 128 * 1024 * 1024
_MAX_HWP_SECTION_COUNT = 2_048
_MAX_HWP_RECORD_COUNT = 2_000_000
_MAX_HWP_TOTAL_RAW_SIZE = 256 * 1024 * 1024
_MAX_HWP_TOTAL_DECOMPRESSED_SIZE = 512 * 1024 * 1024
_MAX_HWP_EXTRACTED_CHARS = 64 * 1024 * 1024
_MAX_HWP_PREVIEW_SIZE = 16 * 1024 * 1024
_MAX_HWPX_XML_ENTRY_SIZE = 64 * 1024 * 1024
_MAX_HWPX_PREVIEW_SIZE = 16 * 1024 * 1024
_MAX_HWPX_SECTION_COUNT = 10_000
_MAX_HWPX_ENTRY_COUNT = 20_000
_MAX_HWPX_TOTAL_UNCOMPRESSED_SIZE = 256 * 1024 * 1024
_MAX_HWPX_COMPRESSION_RATIO = 1_000
_MAX_HWPX_EXTRACTED_CHARS = 64 * 1024 * 1024
_HWPX_MIME_VALUES = {"application/hwp+zip", "application/haansofthwpx", "application/vnd.hancom.hwpx"}
_HWPX_SECTION_ROOT_NAMESPACES = {
    "http://www.hancom.co.kr/hwpml/2011/section",
    "http://www.hancom.co.kr/hwpml/2016/section",
}
_HWPX_PACKAGE_NAMESPACES = {"http://www.idpf.org/2007/opf/"}
_HWPX_HEADER_ROOT_NAMESPACES = {
    "http://www.hancom.co.kr/hwpml/2011/head",
    "http://www.hancom.co.kr/hwpml/2016/head",
}
_HWPX_CONTENT_HPF = "Contents/content.hpf"
_HWPX_HEADER_XML = "Contents/header.xml"
_HWPX_PREVIEW_TEXT = "Preview/PrvText.txt"
_XML_TEXT_TAGS = {"t"}
_XML_BREAK_TAGS = {"br", "lineBreak", "tab"}
_SPACE_RE = re.compile(r"[ \t\f\v]+")
_LINE_SPACE_RE = re.compile(r"[ \t]+\n")
_EXTRA_NEWLINES_RE = re.compile(r"\n{3,}")
_SECTION_NAME_RE = re.compile(r"(?:^|/)section(\d+)\.xml$", re.IGNORECASE)

def _normalize_extracted_text(text: str) -> str:
    normalized = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    normalized = _SPACE_RE.sub(" ", normalized)
    normalized = _LINE_SPACE_RE.sub("\n", normalized)
    normalized = _EXTRA_NEWLINES_RE.sub("\n\n", normalized)
    return normalized.strip()


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag.rsplit(":", 1)[-1]


def _decode_hwpx_preview(content: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16", "cp949", "euc-kr"):
        try:
            return content.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return safe_decode_bytes(content)


def _extract_hwpx_xml_text(xml_bytes: bytes) -> str:
    root = DefusedElementTree.fromstring(xml_bytes)
    paragraphs: list[str] = []

    paragraph_nodes = [node for node in root.iter() if _local_name(node.tag) == "p"]
    for paragraph in paragraph_nodes:
        fragments: list[str] = []
        for node in paragraph.iter():
            local = _local_name(node.tag)
            if local in _XML_TEXT_TAGS and node.text:
                fragments.append(node.text)
            elif local in _XML_BREAK_TAGS:
                fragments.append("\t" if local == "tab" else "\n")
        paragraph_text = _normalize_extracted_text("".join(fragments))
        if paragraph_text:
            paragraphs.append(paragraph_text)

    if paragraphs:
        return _normalize_extracted_text("\n".join(paragraphs))

    fallback_text = "".join(node.text or "" for node in root.iter() if _local_name(node.tag) in _XML_TEXT_TAGS)
    return _normalize_extracted_text(fallback_text)


def _xml_namespace(tag: str) -> str:
    return tag[1:].split("}", 1)[0] if tag.startswith("{") and "}" in tag else ""


def _validate_hwpx_archive(zf: ZipFile) -> set[str]:
    infos = zf.infolist()
    if len(infos) > _MAX_HWPX_ENTRY_COUNT:
        raise ValueError(f"HWPX contains too many ZIP entries: {len(infos)}")

    total_uncompressed = 0
    for info in infos:
        if info.file_size < 0 or info.compress_size < 0:
            raise ValueError(f"HWPX ZIP entry has invalid size metadata: {info.filename}")
        total_uncompressed += info.file_size
        if total_uncompressed > _MAX_HWPX_TOTAL_UNCOMPRESSED_SIZE:
            raise ValueError(
                f"HWPX declared uncompressed size exceeds limit: {total_uncompressed} bytes"
            )
        if info.file_size > 0:
            if info.compress_size == 0 or info.file_size > info.compress_size * _MAX_HWPX_COMPRESSION_RATIO:
                raise ValueError(f"HWPX ZIP compression ratio exceeds limit: {info.filename}")

    names = set(zf.namelist())
    if _HWPX_CONTENT_HPF not in names or _HWPX_HEADER_XML not in names:
        raise ValueError("HWPX package is missing Contents/content.hpf or Contents/header.xml")

    if "mimetype" in names:
        mime_value = _read_zip_entry(zf, "mimetype", max_size=256).decode("ascii", errors="replace").strip()
        if mime_value not in _HWPX_MIME_VALUES:
            raise ValueError(f"unexpected HWPX mimetype value: {mime_value or 'empty'}")

    package_root = DefusedElementTree.fromstring(
        _read_zip_entry(zf, _HWPX_CONTENT_HPF, max_size=_MAX_HWPX_XML_ENTRY_SIZE)
    )
    if _local_name(package_root.tag) != "package" or _xml_namespace(package_root.tag) not in _HWPX_PACKAGE_NAMESPACES:
        raise ValueError("HWPX content.hpf root/namespace is invalid")

    header_root = DefusedElementTree.fromstring(
        _read_zip_entry(zf, _HWPX_HEADER_XML, max_size=_MAX_HWPX_XML_ENTRY_SIZE)
    )
    if _local_name(header_root.tag) != "head" or _xml_namespace(header_root.tag) not in _HWPX_HEADER_ROOT_NAMESPACES:
        raise ValueError("HWPX header.xml root/namespace is invalid")
    return names


def _validate_hwpx_section_xml(xml_bytes: bytes) -> None:
    root = DefusedElementTree.fromstring(xml_bytes)
    if _local_name(root.tag) != "sec" or _xml_namespace(root.tag) not in _HWPX_SECTION_ROOT_NAMESPACES:
        raise ValueError("HWPX section root/namespace is invalid")


def _read_zip_entry(zf: ZipFile, name: str, *, max_size: int) -> bytes:
    info = zf.getinfo(name)
    if info.file_size > max_size:
        raise ValueError(f"HWPX entry is too large: {name} ({info.file_size} bytes)")
    with zf.open(info, "r") as stream:
        data = stream.read(max_size + 1)
    if len(data) > max_size:
        raise ValueError(f"HWPX entry exceeded read limit: {name}")
    return data


def _section_sort_key(name: str) -> tuple[int, str]:
    match = _SECTION_NAME_RE.search(PurePosixPath(name).as_posix())
    return (int(match.group(1)) if match else 2**31 - 1, name.lower())


def _is_ole_compound_file(content: bytes) -> bool:
    return len(content) >= len(_OLE_SIGNATURE) and content.startswith(_OLE_SIGNATURE)


def _parse_hwp_file_header(header: bytes) -> dict[str, Any]:
    if len(header) < 40 or not header.startswith(b"HWP Document File"):
        raise ValueError("invalid HWP FileHeader stream")
    version_raw = int.from_bytes(header[32:36], "little")
    flags = int.from_bytes(header[36:40], "little")
    return {
        "version": ".".join(str((version_raw >> shift) & 0xFF) for shift in (24, 16, 8, 0)),
        "compressed": bool(flags & 0x01),
        "encrypted": bool(flags & 0x02),
        "distribution_document": bool(flags & 0x04),
        "script_saved": bool(flags & 0x08),
        "drm": bool(flags & 0x10),
    }


def _bounded_zlib_decompress(data: bytes, *, wbits: int) -> bytes:
    decompressor = zlib.decompressobj(wbits)
    output = decompressor.decompress(data, _MAX_HWP_DECOMPRESSED_STREAM_SIZE + 1)
    if len(output) > _MAX_HWP_DECOMPRESSED_STREAM_SIZE or decompressor.unconsumed_tail:
        raise ValueError("HWP decompressed stream exceeds size limit")
    output += decompressor.flush()
    if len(output) > _MAX_HWP_DECOMPRESSED_STREAM_SIZE:
        raise ValueError("HWP decompressed stream exceeds size limit")
    if not decompressor.eof:
        raise ValueError("truncated HWP compressed body stream")
    return output


def _decompress_hwp_stream(data: bytes) -> bytes:
    try:
        return _bounded_zlib_decompress(data, wbits=-15)
    except zlib.error:
        try:
            return _bounded_zlib_decompress(data, wbits=zlib.MAX_WBITS)
        except zlib.error as exc:
            raise ValueError("failed to decompress HWP body stream") from exc


def _iter_hwp_records(data: bytes):
    offset = 0
    data_len = len(data)
    while offset + 4 <= data_len:
        header = struct.unpack_from("<I", data, offset)[0]
        offset += 4
        tag_id = header & 0x3FF
        level = (header >> 10) & 0x3FF
        size = (header >> 20) & 0xFFF
        if size == 0xFFF:
            if offset + 4 > data_len:
                raise ValueError("truncated extended HWP record size")
            size = struct.unpack_from("<I", data, offset)[0]
            offset += 4
        if size > _MAX_HWP_RECORD_SIZE:
            raise ValueError(f"HWP record is too large: {size} bytes")
        end = offset + size
        if end > data_len:
            raise ValueError("truncated HWP record payload")
        yield tag_id, level, data[offset:end]
        offset = end


def _decode_hwp_text_record(payload: bytes) -> str:
    if not payload:
        return ""
    if len(payload) % 2:
        payload = payload[:-1]

    output: list[str] = []
    index = 0
    payload_len = len(payload)
    while index + 2 <= payload_len:
        code = int.from_bytes(payload[index : index + 2], "little")
        if code == 0:
            index += 2
            continue
        if code in {0x0009, 0x000A, 0x000D}:
            output.append("\t" if code == 0x0009 else "\n")
            index += 2
            continue
        if code < 0x0020:
            if code in {0x0001, 0x0002, 0x0003, 0x000B, 0x000C, 0x000E, 0x000F, 0x0010, 0x0011}:
                index += min(16, payload_len - index)
            else:
                index += 2
            continue
        output.append(chr(code))
        index += 2
    return "".join(output)


def _hwp_section_index(name: str) -> tuple[int, str]:
    basename = PurePosixPath(name).name
    suffix = basename[len("Section") :] if basename.lower().startswith("section") else ""
    return (int(suffix) if suffix.isdigit() else 2**31 - 1, name.lower())


def _parse_with_unhwp(filename: str, content: bytes, *, expected_format: str) -> ParserResult:
    import unhwp

    with unhwp.parse_bytes(content) as native_result:
        markdown = _normalize_extracted_text(native_result.markdown)
        if not markdown:
            markdown = _normalize_extracted_text(native_result.text)
        if not markdown:
            raise ValueError("unhwp returned empty text")

        detected_format = "hwpx" if expected_format == "hwpx" else "hwp"
        metadata: dict[str, Any] = {
            "parser": expected_format,
            "extractor": "unhwp",
            "engine": "unhwp",
            "format": "markdown",
            "detected_format": detected_format,
        }
        section_count = int(getattr(native_result, "section_count", 0) or 0)
        if section_count > 0:
            metadata["sections"] = section_count

        return ParserResult(
            text=markdown,
            mime_hint=_HWPX_MIME if expected_format == "hwpx" else _HWP_MIME,
            metadata=metadata,
        )


class HwpxParser:
    name = "hwpx"
    priority = 160

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return {".hwpx"}

    @classmethod
    def is_available(cls) -> bool:
        return True

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        try:
            zf = ZipFile(io.BytesIO(content))
        except BadZipFile as exc:
            raise ValueError("invalid HWPX ZIP container") from exc

        with zf:
            names = _validate_hwpx_archive(zf)

        native_error: Exception | None = None
        try:
            return _parse_with_unhwp(filename, content, expected_format="hwpx")
        except Exception as exc:
            native_error = exc

        warnings: list[str] = [f"unhwp unavailable or failed; used Python HWPX fallback: {native_error}"]
        with ZipFile(io.BytesIO(content)) as zf:
            section_names = sorted(
                (name for name in names if _SECTION_NAME_RE.search(PurePosixPath(name).as_posix())),
                key=_section_sort_key,
            )
            if len(section_names) > _MAX_HWPX_SECTION_COUNT:
                raise ValueError(f"HWPX contains too many sections: {len(section_names)}")

            sections: list[str] = []
            extracted_chars = 0
            for section_name in section_names:
                try:
                    xml_bytes = _read_zip_entry(zf, section_name, max_size=_MAX_HWPX_XML_ENTRY_SIZE)
                    _validate_hwpx_section_xml(xml_bytes)
                    section_text = _extract_hwpx_xml_text(xml_bytes)
                except Exception as exc:
                    warnings.append(f"failed to parse {section_name}: {exc}")
                    continue
                if section_text:
                    extracted_chars += len(section_text)
                    if extracted_chars > _MAX_HWPX_EXTRACTED_CHARS:
                        raise ValueError("HWPX extracted text exceeds character limit")
                    sections.append(section_text)

            text = _normalize_extracted_text("\n\n".join(sections))
            extractor = "hwpx_xml"
            if not text and _HWPX_PREVIEW_TEXT in names:
                preview = _read_zip_entry(zf, _HWPX_PREVIEW_TEXT, max_size=_MAX_HWPX_PREVIEW_SIZE)
                text = _normalize_extracted_text(_decode_hwpx_preview(preview))
                extractor = "hwpx_preview_text"
                if text:
                    warnings.append("HWPX section XML returned empty text; used preview fallback")

            if not text:
                raise ValueError("HWPX document contained no extractable text")

            metadata: dict[str, Any] = {
                "parser": cls.name,
                "extractor": extractor,
                "format": "plain_text",
                "sections": len(section_names),
            }
            if "mimetype" in names:
                metadata["container_mime"] = _read_zip_entry(zf, "mimetype", max_size=256).decode(
                    "ascii", errors="replace"
                ).strip()

        return ParserResult(text=text, mime_hint=_HWPX_MIME, metadata=metadata, warnings=warnings)


class HwpParser:
    name = "hwp"
    priority = 160

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return {".hwp"}

    @classmethod
    def is_available(cls) -> bool:
        try:
            import unhwp  # noqa: F401

            return True
        except Exception:
            try:
                import olefile  # noqa: F401

                return True
            except Exception:
                return False

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        native_error: Exception | None = None
        try:
            return _parse_with_unhwp(filename, content, expected_format="hwp")
        except Exception as exc:
            native_error = exc

        if not _is_ole_compound_file(content):
            raise ValueError("invalid HWP OLE compound file")

        import olefile

        try:
            ole = olefile.OleFileIO(io.BytesIO(content))
        except Exception as exc:
            raise ValueError("failed to open HWP OLE container") from exc

        warnings: list[str] = [f"unhwp unavailable or failed; used Python HWP fallback: {native_error}"]
        with ole:
            if not ole.exists("FileHeader"):
                raise ValueError("HWP FileHeader stream is missing")
            file_header = ole.openstream("FileHeader").read(_MAX_HWP_FILE_HEADER_SIZE + 1)
            if len(file_header) > _MAX_HWP_FILE_HEADER_SIZE:
                raise ValueError("HWP FileHeader stream exceeds size limit")
            header_meta = _parse_hwp_file_header(file_header)
            if header_meta["encrypted"] or header_meta["drm"]:
                raise ValueError("encrypted or DRM-protected HWP is not supported")

            section_names = [
                "/".join(parts)
                for parts in ole.listdir(streams=True, storages=False)
                if parts and parts[0].lower() == "bodytext" and parts[-1].lower().startswith("section")
            ]
            section_names.sort(key=_hwp_section_index)
            if not section_names:
                raise ValueError("HWP BodyText section streams are missing")
            if len(section_names) > _MAX_HWP_SECTION_COUNT:
                raise ValueError(f"HWP contains too many sections: {len(section_names)}")

            sections: list[str] = []
            total_raw_size = 0
            total_decompressed_size = 0
            extracted_chars = 0
            record_count = 0
            for section_name in section_names:
                stream = ole.openstream(section_name)
                raw = stream.read(_MAX_HWP_RAW_STREAM_SIZE + 1)
                if len(raw) > _MAX_HWP_RAW_STREAM_SIZE:
                    raise ValueError(f"HWP section stream exceeds size limit: {section_name}")
                total_raw_size += len(raw)
                if total_raw_size > _MAX_HWP_TOTAL_RAW_SIZE:
                    raise ValueError("HWP cumulative raw stream size exceeds limit")
                data = _decompress_hwp_stream(raw) if header_meta["compressed"] else raw
                total_decompressed_size += len(data)
                if total_decompressed_size > _MAX_HWP_TOTAL_DECOMPRESSED_SIZE:
                    raise ValueError("HWP cumulative decompressed stream size exceeds limit")
                section_fragments: list[str] = []
                for tag_id, _level, payload in _iter_hwp_records(data):
                    record_count += 1
                    if record_count > _MAX_HWP_RECORD_COUNT:
                        raise ValueError("HWP record count exceeds limit")
                    if tag_id == 67:  # HWPTAG_PARA_TEXT
                        section_fragments.append(_decode_hwp_text_record(payload))
                section_text = _normalize_extracted_text("".join(section_fragments))
                if section_text:
                    extracted_chars += len(section_text)
                    if extracted_chars > _MAX_HWP_EXTRACTED_CHARS:
                        raise ValueError("HWP extracted text exceeds character limit")
                    sections.append(section_text)

            text = _normalize_extracted_text("\n\n".join(sections))
            extractor = "hwp_bodytext"
            if not text and ole.exists("PrvText"):
                preview = ole.openstream("PrvText").read(_MAX_HWP_PREVIEW_SIZE + 1)
                if len(preview) > _MAX_HWP_PREVIEW_SIZE:
                    raise ValueError("HWP preview text exceeds size limit")
                text = _normalize_extracted_text(_decode_hwpx_preview(preview))
                extractor = "hwp_preview_text"
                if text:
                    warnings.append("HWP BodyText returned empty text; used preview fallback")
            if not text:
                raise ValueError("HWP document contained no extractable text")

            metadata = {
                "parser": cls.name,
                "extractor": extractor,
                "format": "plain_text",
                "sections": len(section_names),
                "records": record_count,
                "hwp_version": header_meta["version"],
                "compressed": header_meta["compressed"],
            }

        return ParserResult(text=text, mime_hint=_HWP_MIME, metadata=metadata, warnings=warnings)
