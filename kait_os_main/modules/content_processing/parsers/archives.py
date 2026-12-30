from __future__ import annotations

import io

from .base import ParserResult


class ArchiveLister:
    name = "archive_lister"
    priority = 10

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return {".zip", ".tar", ".gz", ".tgz"}

    @classmethod
    def is_available(cls) -> bool:
        return True

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        lines: list[str] = []
        try:
            if filename.lower().endswith(".zip"):
                import zipfile

                with zipfile.ZipFile(io.BytesIO(content)) as zf:
                    for info in zf.infolist():
                        lines.append(f"- {info.filename}")
                        if len(lines) > 500:
                            break
            else:
                import tarfile

                mode = "r:gz" if filename.lower().endswith((".gz", ".tgz")) else "r:"
                with tarfile.open(fileobj=io.BytesIO(content), mode=mode) as tf:
                    for m in tf.getmembers():
                        lines.append(f"- {m.name}")
                        if len(lines) > 500:
                            break
        except Exception:
            pass
        text = "\n".join(lines)
        return ParserResult(text=text, mime_hint="application/x-archive")
