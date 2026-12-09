from __future__ import annotations

from pathlib import Path
from typing import List

from .base import ParsedDocument, Parser, Section


class TXTParser(Parser):
    """Extract plain text files as a single section."""

    def parse(self, file_path: Path) -> ParsedDocument:
        try:
            text = file_path.read_text(encoding="utf-8").strip()
        except UnicodeDecodeError:
            text = file_path.read_text(encoding="latin-1").strip()

        if not text:
            raise ValueError(f"Text file is empty: {file_path.name}")

        return ParsedDocument(
            filename=file_path.name,
            sections=[Section(title="Document", content=text, char_start=0, char_end=len(text))],
        )

    def supported_extensions(self) -> List[str]:
        return [".txt"]
