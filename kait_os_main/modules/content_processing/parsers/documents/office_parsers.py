from __future__ import annotations

import io

from ..base import ParserResult


def _docx_paragraph_text(paragraph: object) -> str:
    return str(getattr(paragraph, "text", "") or "").strip()


def _docx_cell_text(cell: object) -> str:
    lines: list[str] = []
    iter_inner_content = getattr(cell, "iter_inner_content", None)
    if not callable(iter_inner_content):
        return str(getattr(cell, "text", "") or "").strip()

    for block in iter_inner_content():
        if hasattr(block, "rows"):
            lines.extend(_docx_table_lines(block))
            continue
        text = _docx_paragraph_text(block)
        if text:
            lines.append(text)
    return "\n".join(lines)


def _docx_table_lines(table: object) -> list[str]:
    lines: list[str] = []
    for row in getattr(table, "rows", ()):
        cell_texts: list[str] = []
        seen_cells: set[int] = set()
        for cell in getattr(row, "cells", ()):
            cell_identity = id(getattr(cell, "_tc", cell))
            if cell_identity in seen_cells:
                continue
            seen_cells.add(cell_identity)
            text = _docx_cell_text(cell)
            if text:
                cell_texts.append(text)
        if cell_texts:
            lines.append("\t".join(cell_texts))
    return lines


def _docx_document_lines(document: object) -> list[str]:
    lines: list[str] = []
    iter_inner_content = getattr(document, "iter_inner_content", None)
    if not callable(iter_inner_content):
        return [
            text
            for paragraph in getattr(document, "paragraphs", ())
            if (text := _docx_paragraph_text(paragraph))
        ]

    for block in iter_inner_content():
        if hasattr(block, "rows"):
            lines.extend(_docx_table_lines(block))
            continue
        text = _docx_paragraph_text(block)
        if text:
            lines.append(text)
    return lines


class DocxParser:
    name = "docx"
    priority = 20

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return {".docx"}

    @classmethod
    def is_available(cls) -> bool:
        try:
            import docx  # noqa: F401

            return True
        except Exception:
            return False

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        import docx

        document = docx.Document(io.BytesIO(content))
        text = "\n".join(_docx_document_lines(document))
        return ParserResult(
            text=text, mime_hint="application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )


class PptxParser:
    name = "pptx"
    priority = 20

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return {".pptx"}

    @classmethod
    def is_available(cls) -> bool:
        try:
            from pptx import Presentation  # noqa: F401

            return True
        except Exception:
            return False

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        from pptx import Presentation

        prs = Presentation(io.BytesIO(content))
        texts: list[str] = []
        for slide in prs.slides:
            for shape in slide.shapes:
                try:
                    if hasattr(shape, "text") and shape.text:
                        texts.append(shape.text)
                except Exception:
                    continue
        return ParserResult(
            text="\n".join(texts), mime_hint="application/vnd.openxmlformats-officedocument.presentationml.presentation"
        )


class XlsxParser:
    name = "xlsx"
    priority = 20

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return {".xlsx"}

    @classmethod
    def is_available(cls) -> bool:
        try:
            import openpyxl  # noqa: F401

            return True
        except Exception:
            return False

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
        lines: list[str] = []
        sheet_names: list[str] = []
        for ws in wb.worksheets:
            sheet_names.append(ws.title)
            lines.append(f"[Sheet] {ws.title}")
            row_count = 0
            for row in ws.iter_rows(values_only=True):
                row_count += 1
                if row_count > 1000:
                    lines.append("... additional rows omitted ...")
                    break
                cells = ["" if c is None else str(c) for c in row]
                lines.append("\t".join(cells))
        return ParserResult(
            text="\n".join(lines),
            mime_hint="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            metadata={"sheets": sheet_names},
        )
