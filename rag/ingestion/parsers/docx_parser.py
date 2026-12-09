from __future__ import annotations

from pathlib import Path
from typing import List

from docx import Document as DocxDocument

from .base import ParsedDocument, Parser, Section


class DOCXParser(Parser):
    """Extract heading-delimited sections from DOCX files."""

    def parse(self, file_path: Path) -> ParsedDocument:
        doc = DocxDocument(str(file_path))
        sections: List[Section] = []
        current_title = "Preamble"
        buffer: List[str] = []
        offset = 0

        for para in doc.paragraphs:
            text = (para.text or "").strip()
            if not text:
                continue
            style_name = (para.style.name if para.style else "") or ""
            if style_name.startswith("Heading"):
                if buffer:
                    joined = "\n".join(buffer)
                    sections.append(
                        Section(
                            title=current_title,
                            content=joined,
                            char_start=offset,
                            char_end=offset + len(joined),
                        )
                    )
                    offset += len(joined) + 1
                    buffer = []
                current_title = text
            else:
                buffer.append(text)

        if buffer:
            joined = "\n".join(buffer)
            sections.append(
                Section(
                    title=current_title,
                    content=joined,
                    char_start=offset,
                    char_end=offset + len(joined),
                )
            )

        if not sections:
            raise ValueError(f"DOCX contains no extractable text: {file_path.name}")

        return ParsedDocument(filename=file_path.name, sections=sections)

    def supported_extensions(self) -> List[str]:
        return [".docx"]
