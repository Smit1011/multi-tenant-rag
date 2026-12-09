from __future__ import annotations

from pathlib import Path
from typing import List

import fitz  # PyMuPDF

from .base import ParsedDocument, Parser, Section


class PDFParser(Parser):
    """Extract text page-by-page from PDF files using PyMuPDF."""

    def parse(self, file_path: Path) -> ParsedDocument:
        doc = fitz.open(str(file_path))
        try:
            if doc.is_encrypted:
                raise ValueError(f"Encrypted PDF is not supported: {file_path.name}")

            sections: List[Section] = []
            offset = 0
            for page_idx in range(len(doc)):
                page = doc[page_idx]
                text = (page.get_text("text") or "").strip()
                if not text:
                    continue
                char_start = offset
                char_end = offset + len(text)
                sections.append(
                    Section(
                        title=f"Page {page_idx + 1}",
                        content=text,
                        char_start=char_start,
                        char_end=char_end,
                        page=page_idx + 1,
                    )
                )
                offset = char_end + 1

            if not sections:
                raise ValueError(f"PDF has no extractable text layer (empty or scanned): {file_path.name}")

            return ParsedDocument(filename=file_path.name, sections=sections)
        finally:
            doc.close()

    def supported_extensions(self) -> List[str]:
        return [".pdf"]
