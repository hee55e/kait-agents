from __future__ import annotations

import io
import json
import os

from ..base import ParserResult, safe_decode_bytes


class PlainTextParser:
    name = "plain_text"
    priority = 10

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return {
            ".txt",
            ".md",
            ".log",
            ".svg",
            ".py",
            ".js",
            ".ts",
            ".tsx",
            ".ini",
            ".env",
        }

    @classmethod
    def is_available(cls) -> bool:
        return True

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        ext = os.path.splitext(filename)[1].lower()
        return ParserResult(
            text=safe_decode_bytes(content),
            mime_hint="image/svg+xml" if ext == ".svg" else "text/plain",
        )


class JsonParser:
    name = "json"
    priority = 20

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return {".json"}

    @classmethod
    def is_available(cls) -> bool:
        return True

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        try:
            obj = json.loads(content.decode("utf-8", errors="replace"))
            return ParserResult(
                text=json.dumps(obj, ensure_ascii=False, indent=2),
                mime_hint="application/json",
                metadata={"valid_json": True},
            )
        except Exception as exc:  # fall back to raw text
            return ParserResult(
                text=safe_decode_bytes(content),
                mime_hint="application/json",
                metadata={"valid_json": False},
                warnings=[f"JSON parse failed: {type(exc).__name__}"],
            )


class YamlParser:
    name = "yaml"
    priority = 20

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return {".yml", ".yaml"}

    @classmethod
    def is_available(cls) -> bool:
        try:
            import yaml  # noqa: F401

            return True
        except Exception:
            return False

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        try:
            import yaml

            obj = yaml.safe_load(safe_decode_bytes(content))
            text = json.dumps(obj, ensure_ascii=False, indent=2)
            return ParserResult(text=text, mime_hint="text/yaml", metadata={"valid_yaml": True})
        except Exception as exc:
            return ParserResult(
                text=safe_decode_bytes(content),
                mime_hint="text/yaml",
                metadata={"valid_yaml": False},
                warnings=[f"YAML parse failed: {type(exc).__name__}"],
            )


class CsvTsvParser:
    name = "csv_tsv"
    priority = 20

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return {".csv", ".tsv"}

    @classmethod
    def is_available(cls) -> bool:
        return True

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        import csv

        ext = os.path.splitext(filename)[1].lower()
        delim = "," if ext == ".csv" else "\t"
        rows: list[str] = []
        try:
            stream = io.StringIO(safe_decode_bytes(content))
            reader = csv.reader(stream, delimiter=delim)
            for row in reader:
                rows.append("\t".join("" if c is None else str(c) for c in row))
        except Exception as exc:
            return ParserResult(
                text=safe_decode_bytes(content),
                mime_hint="text/csv" if ext == ".csv" else "text/tab-separated-values",
                warnings=[f"CSV/TSV parse failed: {type(exc).__name__}"],
            )
        return ParserResult(
            text="\n".join(rows),
            mime_hint="text/csv" if ext == ".csv" else "text/tab-separated-values",
        )
